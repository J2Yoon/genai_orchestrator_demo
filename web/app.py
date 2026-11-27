"""데모용 웹 화면 서버 (:8000).

- 사용자 ↔ 웹 ↔ Main agent. Main이 떠 있으면 Main의 POST /chat 으로 전달한다.
- Main이 아직 없으면(1~4단계 개발 중) '개발용 라우터'가 키워드로 서브 agent(실제 또는 mock)를 직접 호출한다.
  → 화면은 지금부터 쓰고, 5단계에서 Main이 붙으면 자동으로 Main 경로로 전환된다.
- 산출물 조회: result(표 미리보기), analysis(JSON), code(파일 목록·내용)

사용: .venv\\Scripts\\python -m web.app  →  http://127.0.0.1:8000
"""
import asyncio
import os
import re
import time
import uuid
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from contracts import cancel, feedback, progress, results, store
from contracts.client import call_agent, format_for_llm
from contracts.config import DEFAULT_PORTS, TIMEOUTS, get_settings
from contracts.context import new_trace_id, request_context
from contracts.tool_hooks import audit, list_users, resolve_user

HERE = Path(__file__).resolve().parent
app = FastAPI(title="Fab Agents Demo UI")


class ChatIn(BaseModel):
    message: str
    session_id: str | None = None
    user_id: str | None = None  # 부서는 서버(Main·개발 라우터)가 config/users.json에서 찾는다
    trace_id: str | None = None  # 화면이 미리 만든 요청 번호 (진행 상태 조회용)


class Step(BaseModel):
    agent: str
    task: str
    status: str
    elapsed_ms: int
    artifacts: list[dict] = []


class ChatOut(BaseModel):
    session_id: str
    trace_id: str
    mode: str  # "main" | "dev-router"
    answer: str
    steps: list[Step] = []
    artifacts: list[dict] = []
    notes: list[dict] = []  # 판단 근거 '어떻게 찾았나' (U0) — {kind, text, agent}
    suggestions: list[dict] = []  # 다음 질문 추천 (U3) — {label, kind: send|fill|open, prompt?, artifact?}
    limits: list[dict] = []  # 답 머리 ⚠ 확인할 점 (T1) — {kind: 못 함|가정, text}
    freshness: dict | None = None  # 답 머리 🕒 기준 시점 (T1) — {today, data}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(HERE / "index.html", headers={"Cache-Control": "no-store"})  # 화면 수정이 바로 보이게


@app.get("/api/health")
def health() -> dict:
    out = {}
    for agent in DEFAULT_PORTS:
        try:
            r = httpx.get(get_settings().agent_url(agent) + "/health", timeout=1.0)
            out[agent] = "up" if r.status_code == 200 else "down"
        except httpx.HTTPError:
            out[agent] = "down"
    return out


def _main_up() -> bool:
    try:
        return httpx.get(get_settings().agent_url("main") + "/health", timeout=1.0).status_code == 200
    except httpx.HTTPError:
        return False


@app.post("/api/chat")
def chat(body: ChatIn) -> ChatOut:
    session_id = body.session_id or uuid.uuid4().hex[:12]
    if _main_up():
        try:
            r = httpx.post(
                get_settings().agent_url("main") + "/chat",
                json={"message": body.message, "session_id": session_id, "user_id": body.user_id, "trace_id": body.trace_id},
                timeout=TIMEOUTS["main"],
            )
            r.raise_for_status()
            data = r.json()
            return ChatOut(
                session_id=session_id, mode="main", trace_id=data.get("trace_id", "-"), answer=data.get("answer", ""),
                steps=data.get("steps", []), artifacts=data.get("artifacts", []), notes=data.get("notes", []),
                suggestions=data.get("suggestions", []), limits=data.get("limits", []), freshness=data.get("freshness"),
            )
        except httpx.HTTPError as e:
            return ChatOut(session_id=session_id, trace_id="-", mode="main", answer=f"[시스템 오류] Main agent 호출 실패: {e}")
    user = resolve_user(body.user_id)
    if user is None:
        return ChatOut(session_id=session_id, trace_id="-", mode="dev-router",
                       answer=f"[권한 없음] 등록되지 않은 사용자입니다: {body.user_id}")
    return _dev_route(body.message, session_id, user, body.trace_id)


def _chat_out(data: dict, session_id: str, mode: str = "main") -> dict:
    return ChatOut(
        session_id=data.get("session_id") or session_id, mode=mode, trace_id=data.get("trace_id", "-"),
        answer=data.get("answer", ""), steps=data.get("steps", []), artifacts=data.get("artifacts", []),
        notes=data.get("notes", []), suggestions=data.get("suggestions", []), limits=data.get("limits", []),
        freshness=data.get("freshness"),
    ).model_dump()


# ---------------- 접수·조회 (M-4, docs/async_chat_plan.md) ----------------
# 긴 연결 하나로 답을 기다리지 않는다 — 접수 즉시 요청 번호, 답은 /api/result로 찾아간다(사내 프록시의 유휴 연결 제한 대응)
@app.post("/api/chat/submit")
def chat_submit(body: ChatIn) -> dict:
    session_id = body.session_id or uuid.uuid4().hex[:12]
    if not _main_up():  # 개발 라우터는 짧으니 바로 답
        return {"status": "done", "trace_id": "-", "session_id": session_id, "result": chat(body).model_dump()}
    try:
        r = httpx.post(get_settings().agent_url("main") + "/chat/submit",
                       json={"message": body.message, "session_id": session_id, "user_id": body.user_id,
                             "trace_id": body.trace_id}, timeout=10.0)
        r.raise_for_status()
        data = r.json()
    except httpx.HTTPError as e:
        return {"status": "done", "trace_id": "-", "session_id": session_id,
                "result": _chat_out({"answer": f"[시스템 오류] Main agent 접수 실패: {e}"}, session_id)}
    if data.get("status") == "done":
        data["result"] = _chat_out(data.get("result") or {}, session_id)
    return data


class ResultIn(BaseModel):
    user_id: str | None = None
    wait: float = 0.0


RESULT_STALE_S = TIMEOUTS["main"] + 60  # running이 이보다 오래면 Main이 죽은 것으로 본다


@app.post("/api/result/{trace_id}")
async def chat_result(trace_id: str, body: ResultIn) -> dict:
    """요청 결과: running이면 wait초(상한 20초)까지 기다렸다가 빈 응답 → 화면이 다시 요청. 본인 요청만."""
    if results.path_for(trace_id) is None:
        raise HTTPException(400, "잘못된 trace_id")
    deadline = time.monotonic() + min(max(body.wait, 0.0), LONG_POLL_MAX)
    while True:
        rec = results.read(trace_id)
        if rec is None:
            raise HTTPException(404, "접수된 요청이 없습니다")
        if rec.get("user_id") != (body.user_id or None):
            raise HTTPException(403, "본인 요청만 볼 수 있습니다")
        status = rec.get("status")
        if status == "running" and time.time() - float(rec.get("started") or 0) > RESULT_STALE_S:
            status = "lost"
        if status != "running":
            out = {"trace_id": trace_id, "status": status}
            if status == "done":
                out["result"] = _chat_out(rec.get("result") or {}, rec.get("session_id") or "")
                out["result"]["feedback"] = feedback.latest(trace_id)  # 이미 누른 평가 (T2)
            return out
        if time.monotonic() >= deadline:
            return {"trace_id": trace_id, "status": "running"}
        await asyncio.sleep(LONG_POLL_CHECK)


# ---------------- 답변 평가 👍/👎 (T2, docs/feedback_plan.md) ----------------
class FeedbackIn(BaseModel):
    user_id: str | None = None
    rating: str
    reasons: list[str] = []
    comment: str = ""


@app.get("/api/feedback/reasons")
def feedback_reasons() -> dict:
    return feedback.REASONS


@app.post("/api/feedback/{trace_id}")
def give_feedback(trace_id: str, body: FeedbackIn) -> dict:
    """본인이 받은 답에만. 같은 답에 다시 누르면 마지막 값이 유효."""
    user = resolve_user(body.user_id)
    try:
        rec = feedback.record(trace_id, body.user_id, body.rating, body.reasons, body.comment,
                              dept=getattr(user, "dept", None))
    except feedback.FeedbackError as e:
        raise HTTPException(e.status, str(e)) from None
    return {"trace_id": trace_id, "rating": rec["rating"], "reasons": rec["reasons"]}


@app.get("/api/users")
def users() -> list[dict]:
    return list_users()


class CancelIn(BaseModel):
    user_id: str | None = None


@app.post("/api/cancel/{trace_id}")
def cancel_request(trace_id: str, body: CancelIn) -> dict:
    """요청 취소 (U7, docs/cancel_plan.md) — 표시 파일만 남긴다. 각 agent가 다음 단계 전에 보고 멈춘다. 요청한 본인만."""
    if progress.path_for(trace_id) is None:
        raise HTTPException(400, "잘못된 trace_id")
    ok, reason = cancel.request(trace_id, body.user_id or "")
    audit({"agent": "web", "tool": "cancel", "trace_id": trace_id, "user_id": body.user_id,
           "decision": "allow" if ok else "deny", "reason": reason or "사용자 취소"})
    if not ok:
        raise HTTPException(404 if reason == "진행 중인 요청이 없습니다" else 403, reason)
    return {"trace_id": trace_id, "cancelled": True}


LONG_POLL_MAX = 20.0     # 초. 사내 프록시의 유휴 연결 제한(보통 30~60초)보다 짧게
LONG_POLL_CHECK = 0.3     # 초. 서버 안에서 진행 파일을 확인하는 간격 (네트워크 트래픽 아님)


@app.get("/api/progress/{trace_id}")
async def progress_events(trace_id: str, after: int = 0, wait: float = 0.0) -> dict:
    """진행 상태: after번째 이후 이벤트만.
    wait>0이면 롱 폴링 — 새 이벤트가 생길 때까지 최대 wait초(상한 20초) 응답을 붙잡는다. 없으면 빈 목록으로 답하고
    화면이 다시 요청한다. 평범한 요청·응답이라 프록시 버퍼링 영향을 받지 않고, 요청 수는 단계 수만큼만 생긴다.
    async + asyncio.sleep이라 기다리는 동안 서버 스레드를 잡고 있지 않는다."""
    path = progress.path_for(trace_id)
    if path is None:
        raise HTTPException(400, "잘못된 trace_id")
    after = max(0, after)
    deadline = time.monotonic() + min(max(wait, 0.0), LONG_POLL_MAX)
    seen_size = -1
    while True:
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        events = []
        if size != seen_size:  # 파일이 바뀌었을 때만 읽는다
            seen_size = size
            events = progress.read(trace_id, after)
        if events or time.monotonic() >= deadline:
            return {"trace_id": trace_id, "events": events}
        await asyncio.sleep(LONG_POLL_CHECK)


# ---------------- 개발용 라우터 (Main 대체, 5단계 전까지) ----------------
_SESSION_REFS: dict[str, list[str]] = {}  # 세션별 마지막 analysis_id (D02 흉내)
_CODE = re.compile(r"코드|인터록|C\+\+|c\+\+|모듈|스크립트")
_ANALYSIS = re.compile(r"원인|분석|비교|추이|pareto|Pareto|패턴|영향|이유")


def _run(agent: str, task: str, refs: list[str], steps: list[Step]):
    t = time.perf_counter()
    resp = call_agent(agent, task, refs)
    steps.append(Step(
        agent=agent, task=task, status=resp.error_kind or resp.status,
        elapsed_ms=round((time.perf_counter() - t) * 1000), artifacts=[a.model_dump() for a in resp.artifacts],
    ))
    return resp


def _dev_route(message: str, session_id: str, user=None, trace_id: str | None = None) -> ChatOut:
    trace_id = trace_id if progress.valid_client_trace(trace_id) else new_trace_id()
    cancel.register_owner(trace_id, getattr(user, "user_id", None))
    steps: list[Step] = []
    with request_context(trace_id, 0, "main", user):
        wants_code, wants_analysis = bool(_CODE.search(message)), bool(_ANALYSIS.search(message))
        if wants_code:
            refs = list(_SESSION_REFS.get(session_id, []))
            parts = []
            if wants_analysis or not refs:
                a = _run("analysis", message, [], steps)
                parts.append(format_for_llm(a))
                refs = [x.id for x in a.artifacts if x.kind == "analysis"] or refs
                if a.status == "error":
                    return _out(session_id, trace_id, "\n\n".join(parts), steps)
            c = _run("codegen", f"{message} (분석 결과 참조: {', '.join(refs)})", refs, steps)
            parts.append(format_for_llm(c))
            answer = "\n\n---\n\n".join(parts)
        elif wants_analysis:
            a = _run("analysis", message, [], steps)
            _SESSION_REFS[session_id] = [x.id for x in a.artifacts if x.kind == "analysis"]
            answer = format_for_llm(a)
        else:
            answer = format_for_llm(_run("db", message, [], steps))
    return _out(session_id, trace_id, answer, steps)


def _out(session_id: str, trace_id: str, answer: str, steps: list[Step]) -> ChatOut:
    arts = [a for s in steps for a in s.artifacts]
    return ChatOut(session_id=session_id, trace_id=trace_id, mode="dev-router", answer=answer, steps=steps, artifacts=arts)


# ---------------- 산출물 조회 ----------------
@app.get("/api/artifact/{obj_id}")
def artifact(obj_id: str, user_id: str | None = None) -> dict:
    """산출물 조회. 서버가 user_id로 부서를 찾아 읽기 권한을 확인한다 (R1) — 본인·같은 부서만, 거부는 403 + 감사 로그."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", obj_id):
        raise HTTPException(400, "잘못된 ID")
    user = resolve_user(user_id)
    if user is None:
        raise HTTPException(403, "등록되지 않은 사용자입니다")
    try:
        with request_context("web-artifact", 0, "web", user):  # store가 현재 사용자로 권한 확인
            return _artifact_body(obj_id)
    except store.StoreAccessError as e:
        raise HTTPException(403, str(e)) from e
    except store.StoreError as e:
        raise HTTPException(404, str(e)) from e


def _artifact_body(obj_id: str) -> dict:
    kind = store.kind_of(obj_id)
    if kind == "result":
        df = store.load_result(obj_id)
        return {"kind": kind, "rows": len(df), "columns": list(map(str, df.columns)),
                "preview": df.head(30).astype(str).values.tolist()}
    if kind == "analysis":
        return {"kind": kind, "json": store.load_analysis(obj_id).model_dump(by_alias=True)}
    if kind == "chart":
        return {"kind": kind, "chart": store.load_chart(obj_id)}
    root = store.artifact_dir(obj_id)
    files = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.stat().st_size < 200_000:
            files.append({"path": p.relative_to(root).as_posix(), "content": p.read_text(encoding="utf-8", errors="replace")})
    return {"kind": kind, "files": files}


# ---------------- 추적 보기 (운영자용, docs/trace_view_plan.md) ----------------
def _trace_viewer(user_id: str | None, what: str) -> None:
    """남의 질문·SQL이 보이는 화면이다 — 허용된 사용자만. 데모는 로그인이 없어 형식적인 제한(회사에서는 사내 인증의 운영자 권한)."""
    from contracts import trace_view

    ok = bool(user_id) and resolve_user(user_id) is not None and trace_view.can_view(user_id)
    audit({"agent": "web", "tool": "trace_view", "trace_id": what, "user_id": user_id,
           "decision": "allow" if ok else "deny", "rule": "trace-view-admin"})
    if not ok:
        raise HTTPException(403, "추적 보기 권한이 없습니다")


@app.get("/flow.js")
def flow_js() -> FileResponse:
    return FileResponse(HERE / "flow.js", media_type="text/javascript", headers={"Cache-Control": "no-store"})


@app.get("/flow.css")
def flow_css() -> FileResponse:
    return FileResponse(HERE / "flow.css", media_type="text/css", headers={"Cache-Control": "no-store"})


@app.get("/api/flow/{trace_id}")
def my_flow(trace_id: str, user_id: str | None = None) -> dict:
    """질문 화면의 흐름도 (docs/flow_live_plan.md): 본인 질문 또는 관리자.
    호출 상세(SQL·코드·인자·거부 사유)도 본인·관리자에게 (FLOW_DETAILS_FOR_OWNER=0이면 관리자만)."""
    from contracts import trace_view

    if progress.path_for(trace_id) is None:
        raise HTTPException(400, "잘못된 ID")
    admin = bool(user_id) and resolve_user(user_id) is not None and trace_view.can_view(user_id)
    mine = bool(user_id) and resolve_user(user_id) is not None and trace_view.owner_of_trace(trace_id) == user_id
    audit({"agent": "web", "tool": "flow_view", "trace_id": trace_id, "user_id": user_id,
           "decision": "allow" if admin or mine else "deny", "rule": "flow-admin" if admin else "flow-owner"})
    if not (admin or mine):
        raise HTTPException(403, "본인 질문의 흐름만 볼 수 있습니다")
    events = progress.read_flow(trace_id)
    # 호출 상세(SQL·코드·인자): 관리자 + 본인(질문한 사람은 그 데이터와 관련 있는 사람). 본인에게 숨기려면 FLOW_DETAILS_FOR_OWNER=0
    if admin or os.getenv("FLOW_DETAILS_FOR_OWNER", "1") != "0":
        return {"trace_id": trace_id, "details": True, **trace_view.flow_details(trace_id, events, admin=admin)}  # 오류 원문은 관리자만
    # 상세는 숨겨도 '어디서 왜 실패했나'(원인 문장·할 일)는 본인에게 보여 준다 (docs/flow_error_plan.md)
    evs, failures = trace_view.attach_failures(trace_id, events)
    return {"trace_id": trace_id, "details": False, "events": evs, "failures": failures}


@app.get("/trace")
def trace_page() -> FileResponse:
    return FileResponse(HERE / "trace.html", headers={"Cache-Control": "no-store"})


@app.get("/api/traces")
def traces(user_id: str | None = None, days: int = 3, limit: int = 100) -> dict:
    from contracts import trace_view

    _trace_viewer(user_id, "list")
    return {"traces": trace_view.list_traces(days=max(1, min(days, 14)), limit=max(1, min(limit, 300)))}


@app.get("/api/trace/{trace_id}")
def trace_detail(trace_id: str, user_id: str | None = None) -> dict:
    from contracts import trace_view

    if not re.fullmatch(r"[A-Za-z0-9_.-]+", trace_id):
        raise HTTPException(400, "잘못된 ID")
    _trace_viewer(user_id, trace_id)
    out = trace_view.build_trace(trace_id)
    if out is None:
        raise HTTPException(404, "그 요청의 기록이 없습니다")
    return out


@app.get("/api/trace/{trace_id}/flow")
def trace_flow(trace_id: str, user_id: str | None = None) -> dict:
    """흐름도 재생용 진행 이벤트 전부 (docs/agent_flow_plan.md). 추적 보기와 같은 권한(관리자)."""
    if progress.path_for(trace_id) is None:
        raise HTTPException(400, "잘못된 ID")
    from contracts import trace_view

    _trace_viewer(user_id, trace_id + ":flow")
    # 이벤트에 호출 번호(call)를 붙이고, 호출 상세(인자·SQL·코드·허용 여부)와 agent별 계획을 함께 (docs/flow_detail_plan.md)
    return {"trace_id": trace_id, **trace_view.flow_details(trace_id, progress.read_flow(trace_id), admin=True)}


def main() -> None:
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")


if __name__ == "__main__":
    main()
