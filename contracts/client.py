"""다른 에이전트 호출 (원본 architecture-guide 3장 '호출하는 쪽').

- trace_id는 그대로, depth는 +1 (contextvars에서 꺼냄)
- 인프라 실패(연결 실패, 타임아웃, HTTP 오류)는 예외를 던지지 않고 error_kind=system 응답으로 변환
- 재시도: 연결 실패에 한해 이 계층에서만 1회 (원본 5장: 재시도는 한 계층에서만)
"""
import time

import httpx

from contracts.config import TIMEOUTS, get_settings
from contracts.context import get_agent, get_depth, get_trace_id, get_user, record_sub_failure, remaining_time
from contracts.log_utils import log_event
from contracts import compat
from contracts.schemas import CONTRACT_VERSION, AgentRequest, AgentResponse

DEADLINE_MARGIN_S = 3.0  # 하위 agent에 주는 시간 = 내 타임아웃 − 이만큼 (M-7)


def call_agent(
    target: str,
    task: str,
    input_refs: list[str] | None = None,
    *,
    timeout: float | None = None,
    transport: httpx.BaseTransport | None = None,
) -> AgentResponse:
    from contracts.cancel import raise_if_cancelled

    raise_if_cancelled()  # 취소·마감 지난 요청이 하위 agent를 새로 깨우지 않게 (U7·M-7)
    timeout = timeout or TIMEOUTS[target]
    rem = remaining_time()
    if rem is not None:
        timeout = min(timeout, rem)  # 내 마감보다 오래 기다리지 않는다 — 분석 → DB처럼 중첩돼도 (M-7)
    # 하위 agent는 호출자보다 조금 먼저 멈춰서, 끊긴 연결 대신 '[시간 초과]' 응답을 돌려준다
    req = AgentRequest(task=task, trace_id=get_trace_id(), depth=get_depth() + 1, input_refs=input_refs or [],
                       user=get_user(),  # 사용자는 그대로 하위 agent로 (부서별 권한)
                       time_budget_s=max(timeout - DEADLINE_MARGIN_S, 0.0), contract=CONTRACT_VERSION)
    url = get_settings().agent_url(target) + "/v1/invoke"
    started = time.perf_counter()
    resp: AgentResponse
    for attempt in (1, 2):
        try:
            with httpx.Client(timeout=timeout, transport=transport) as client:
                r = client.post(url, json=req.model_dump())
                r.raise_for_status()
                body = r.json()
                # 형식 검사보다 버전을 먼저 본다 — MAJOR가 다르면 형식 오류 대신 원인이 분명한 '버전 불일치'로
                theirs = body.get("contract") if isinstance(body, dict) else None
                if compat.record(target, theirs) == "block":
                    resp = AgentResponse.fail(compat.mismatch_message(target, theirs), code="CONTRACT_MISMATCH")
                else:
                    resp = AgentResponse.model_validate(body)
            break
        except httpx.ConnectError as e:
            resp = AgentResponse.fail(f"{target} agent에 연결하지 못했습니다 ({e}). 프로세스가 떠 있는지 확인하세요.",
                                      code="AGENT_DOWN")
            if attempt == 1:
                time.sleep(0.5)
                continue
        except httpx.TimeoutException:
            resp = AgentResponse.fail(f"{target} agent 응답 시간 초과({timeout:.0f}s). 범위를 좁혀 다시 요청하세요.",
                                      code="AGENT_TIMEOUT")
            break
        except httpx.HTTPStatusError as e:  # 하위 agent가 HTTP 오류로 답함 (500·501·502·503·504 …) — 상태 코드를 원인으로 (T4)
            status = e.response.status_code
            resp = AgentResponse.fail(f"{target} agent HTTP {status} 오류", code="AGENT_HTTP", http=status)
            break
        except httpx.HTTPError as e:
            resp = AgentResponse.fail(f"{target} agent 호출 실패: {e}", code="AGENT_DOWN")
            break
        except ValueError as e:  # 계약 위반 응답
            resp = AgentResponse.fail(f"{target} agent 응답이 계약 형식이 아닙니다: {e}", code="BAD_CONTRACT")
            break
    if resp.status == "error" and resp.error_kind not in ("missing_info", "cancelled"):
        record_sub_failure(target, resp.error_code or "INTERNAL", resp.error_http, resp.caused_by)  # 내 실패의 원인 후보 (caused_by)
    log_event(
        get_agent(), "call", trace_id=req.trace_id, depth=req.depth, target=target,
        elapsed_ms=round((time.perf_counter() - started) * 1000), status=resp.status, error_kind=resp.error_kind,
        error_code=resp.error_code, error_http=resp.error_http,
        # 오류 원문은 로그에만 — LLM에는 사용자용 문장이 간다 (B48). 추적 보기·흐름도 상세(관리자)가 여기서 읽는다
        **({"error": str(resp.error or "")[:300]} if resp.status == "error" and resp.error_kind not in ("missing_info", "cancelled") else {}),
    )
    return resp


def system_error_text(resp: AgentResponse, agent: str | None = None) -> str:
    """시스템 오류를 LLM에 줄 문장 (B48). 오류 원문(resp.error — 'WinError 10061', 예외 이름, 내부 주소)은 넣지 않는다 —
    LLM이 답에 그대로 옮겨 적기 때문. 원인 코드표(contracts/errors.py)의 사용자용 문장만. 원인이 아래에서 올라왔으면 그 원인으로."""
    from contracts.errors import describe

    cb = resp.caused_by or {}
    if cb.get("agent") and cb.get("error_code"):
        cause, action, retry = describe(cb["error_code"], cb["agent"], cb.get("error_http"))
    else:
        cause, action, retry = describe(resp.error_code, agent, resp.error_http)
    return (f"[시스템 오류] {cause}.\n"
            f"사용자에게는 위 원인과 '{action}'만 전한다. 오류 코드·서버·프로세스 이름·원인 추측을 덧붙이지 않는다.\n"
            + ("같은 요청을 지금 다시 보내지 않는다." if retry else "다시 시도해도 같은 결과다 — 다시 호출하지 않는다."))


def format_for_llm(resp: AgentResponse, agent: str | None = None) -> str:
    """툴 return용 문자열. LLM이 읽고 재시도·되묻기·설명을 판단할 수 있게.
    agent: 부른 하위 agent 이름 — 시스템 오류 문장에 쓴다(없으면 '하위 agent')."""
    if resp.status == "error":
        if (resp.error_kind or "system") == "system":
            return system_error_text(resp, agent)
        head = {"missing_info": "[정보 부족]", "not_allowed": "[처리 불가]", "system": "[시스템 오류]", "cancelled": "[취소됨]"}.get(
            resp.error_kind or "system", "[오류]"
        )
        msg = resp.error or ""
        if not msg.startswith(head):
            msg = f"{head} {msg}"
        if resp.missing:
            msg += f"\n빠진 항목: {', '.join(resp.missing)}"
        return msg
    out = resp.result
    if resp.artifacts:
        refs = "\n".join(f"- {a.kind}: {a.id} ({a.summary})" for a in resp.artifacts)
        out += f"\n\n[산출물 참조]\n{refs}"
    elif resp.result_id:
        out += f"\n\n[산출물 참조]\n- result: {resp.result_id}"
    return out
