"""에이전트 서버 팩토리 (원본 architecture-guide 3장 '서버 쪽').

각 에이전트는 handler(AgentRequest) -> AgentResponse 하나만 구현하고 make_app으로 감싼다.
- depth 검사 (MAX_DEPTH 초과 거부)
- contextvars(trace_id, depth, agent) 설정 → 하위 호출에 자동 전파
- 예외는 HTTP 200 + status=error(system)로 변환, 스택 트레이스는 로그에만
- 정보 부족(missing_info)은 실패 로그로 남기지 않음 (clarification-flow 5.1)
"""
import time
import traceback
from typing import Callable

import uvicorn
from fastapi import FastAPI

from contracts import cancel, compat, progress
from contracts.config import get_settings
from contracts.context import request_context, sub_failures
from contracts.errors import classify_exception
from contracts.log_utils import log_event
from contracts.schemas import CONTRACT_VERSION, MAX_DEPTH, AgentRequest, AgentResponse
from contracts.tool_hooks import DENIED_MESSAGE, agent_blocked, audit, track_denials

Handler = Callable[[AgentRequest], AgentResponse]


def _attach_cause(resp: AgentResponse) -> None:
    """실패 응답에 원인 코드를 채운다 (T4). 이번 요청 안에서 하위 호출이 실패했으면 그 원인을 caused_by로 —
    분석이 DB 때문에 실패하면 DB의 코드가 위로 따라 올라온다. 하위 응답이 이미 caused_by를 가졌으면 가장 아래 원인을 쓴다."""
    if resp.status == "ok" or resp.error_kind in ("missing_info", "cancelled"):
        return
    subs = sub_failures()
    if subs and resp.caused_by is None and resp.error_kind == "system":
        last = subs[-1]
        resp.caused_by = last.get("caused_by") or {k: last[k] for k in ("agent", "error_code", "error_http")}  # 가장 아래 원인
        if resp.error_code is None:
            resp.error_code = resp.caused_by.get("error_code")
            resp.error_http = resp.caused_by.get("error_http")
    if resp.error_code is None:
        resp.error_code = "NOT_ALLOWED" if resp.error_kind == "not_allowed" else "INTERNAL"


def make_app(agent: str, handler: Handler) -> FastAPI:
    app = FastAPI(title=f"{agent} agent", version=CONTRACT_VERSION)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "agent": agent, "contract": CONTRACT_VERSION}

    @app.post("/v1/invoke")
    def invoke(req: AgentRequest) -> AgentResponse:
        resp = _invoke(req)
        resp.contract = CONTRACT_VERSION  # 호출자가 버전을 대조한다 (1.10)
        return resp

    def _invoke(req: AgentRequest) -> AgentResponse:
        if compat.check(req.contract) == "block":  # 보낸 쪽 MAJOR가 다르면 해석하지 않는다 (버전 없는 옛 호출자는 통과)
            log_event(agent, "contract_block", trace_id=req.trace_id, theirs=req.contract, mine=CONTRACT_VERSION)
            return AgentResponse.fail(compat.mismatch_message("호출한", req.contract), code="CONTRACT_MISMATCH")
        if req.depth > MAX_DEPTH:
            return AgentResponse.fail(f"호출 깊이 초과 (depth={req.depth} > {MAX_DEPTH})", kind="not_allowed")
        started = time.perf_counter()
        dept = req.user.dept if req.user else None
        timed_out = False
        with request_context(req.trace_id, req.depth, agent, req.user, req.time_budget_s), track_denials() as denied:
            name = progress.AGENT_NAME.get(agent, agent)
            progress.emit("start", "agent", f"{name} 작업 시작", progress.plain_task(req.task))
            if agent_blocked(dept, agent):  # 이 부서는 이 agent를 아예 못 쓴다 → LLM 부르기 전에 거절
                audit({"agent": agent, "tool": "*", "trace_id": req.trace_id, "user_id": getattr(req.user, "user_id", None),
                       "dept": dept, "decision": "deny", "rule": "dept:agent-blocked", "reason": "요청 입구에서 거절"})
                resp = AgentResponse.fail(DENIED_MESSAGE, kind="not_allowed")
            else:
                try:
                    cancel.raise_if_cancelled()
                    resp = handler(req)
                except cancel.DeadlineExceeded:  # 호출자의 시간 예산이 끝남 → 더 일해도 버려진다 (M-7)
                    timed_out, resp = True, AgentResponse.fail(cancel.DEADLINE_MESSAGE, code="AGENT_TIMEOUT")
                except cancel.RequestCancelled:
                    resp = AgentResponse.fail(cancel.CANCELLED_MESSAGE, kind="cancelled")
                except Exception as e:  # noqa: BLE001 - 계약상 모든 내부 실패는 응답으로
                    log_event(agent, "exception", trace_id=req.trace_id, depth=req.depth, tb=traceback.format_exc())
                    code, http = classify_exception(e)  # LLM API 429·529·5xx·401·400, 연결, 재귀 상한 … (T4)
                    resp = AgentResponse.fail(f"{agent} agent 내부 오류: {type(e).__name__}: {e}", code=code, http=http)
                if cancel.is_cancelled(req.trace_id):  # handler 안에서 예외가 삼켜졌어도 취소된 요청의 결과는 버린다 (U7)
                    resp = AgentResponse.fail(cancel.CANCELLED_MESSAGE, kind="cancelled")
                elif resp.status != "ok" and cancel.deadline_passed():  # 마감 때문에 실패했는데 예외가 삼켜진 경우 (M-7)
                    timed_out, resp = True, AgentResponse.fail(cancel.DEADLINE_MESSAGE, code="AGENT_TIMEOUT")
                    # 마감 직후 끝난 성공 결과는 버리지 않는다 — 호출자는 여유(3초) 동안 아직 기다리고 있다
                elif denied and resp.status != "ok":  # 실행 중 거부 때문에 실패 → LLM 문장 대신 정해진 not_allowed
                    resp = AgentResponse.fail(DENIED_MESSAGE, kind="not_allowed")
            _attach_cause(resp)
            done = {"ok": "완료", "not_allowed": "권한 없음", "missing_info": "정보 부족", "cancelled": "취소됨"}.get(
                resp.status if resp.status == "ok" else (resp.error_kind or ""), "실패")
            if timed_out:
                done = "시간 초과"
            progress.emit("end", "agent", f"{name} {done}", status=resp.status if resp.status == "ok" else (resp.error_kind or "error"),
                          elapsed_ms=round((time.perf_counter() - started) * 1000))
        elapsed = round((time.perf_counter() - started) * 1000)
        fields = dict(trace_id=req.trace_id, depth=req.depth, elapsed_ms=elapsed, status=resp.status, error_kind=resp.error_kind,
                      time_budget_s=req.time_budget_s, timed_out=timed_out, error_code=resp.error_code,
                      error_http=resp.error_http, caused_by=resp.caused_by)
        if resp.status == "error" and resp.error_kind != "missing_info":
            fields["error"] = resp.error
            fields["task"] = req.task
        log_event(agent, "invoke", **fields)
        return resp

    return app


def serve(agent: str, handler: Handler) -> None:
    """127.0.0.1에만 바인딩 (main 제외 외부 노출 금지). worker 1개."""
    port = get_settings().agent_port(agent)
    uvicorn.run(make_app(agent, handler), host="127.0.0.1", port=port, workers=1, log_level="warning")
