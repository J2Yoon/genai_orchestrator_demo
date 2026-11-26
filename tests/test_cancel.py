"""U7: 요청 취소 (LLM 없음) — docs/cancel_plan.md."""
import sqlite3
import sys
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from contracts import cancel
from contracts import progress as pg
from contracts import tool_hooks as th
from contracts.client import call_agent
from contracts.context import request_context
from contracts.schemas import AgentResponse, UserInfo
from contracts.server import make_app

PROC = UserInfo(user_id="proc01", dept="공정설계")
T = "tr-00000000c1"


def _cancel(trace=T, user="proc01"):
    cancel.register_owner(trace, user)
    return cancel.request(trace, user)


# ---------------- 표시 파일 · 권한 ----------------
def test_only_owner_can_cancel():
    assert cancel.request(T, "proc01") == (False, "진행 중인 요청이 없습니다")
    cancel.register_owner(T, "proc01")
    assert cancel.request(T, "circuit01") == (False, "본인 요청만 취소할 수 있습니다")
    assert not cancel.is_cancelled(T)
    assert cancel.request(T, "proc01") == (True, "")
    assert cancel.is_cancelled(T)
    assert any(e["step"] == "cancel" for e in pg.read(T))  # 화면에 '곧 멈춥니다'


def test_bad_trace_and_outside_request():
    assert cancel.request("../x", "proc01")[0] is False
    assert not cancel.is_cancelled()  # 요청 밖
    cancel.raise_if_cancelled()  # 요청 밖이면 아무것도 안 함 (평가 스크립트)


# ---------------- 확인 지점 ----------------
def test_tool_and_model_calls_stop_after_cancel():
    mw = th.tool_hook_middleware("analysis")
    req = SimpleNamespace(tool_call={"name": "read_skill", "args": {"name": "x"}, "id": "c1"})
    ran = []
    with request_context(T, 1, "analysis", PROC):
        mw.wrap_tool_call(req, lambda r: ran.append(1) or "ok")  # 취소 전: 실행
        _cancel()
        with pytest.raises(cancel.RequestCancelled):
            mw.wrap_tool_call(req, lambda r: ran.append(2) or "ok")
        with pytest.raises(cancel.RequestCancelled):
            mw.wrap_model_call(SimpleNamespace(messages=[]), lambda r: "llm")
    assert ran == [1]  # 두 번째 도구는 실행되지 않음


def test_call_agent_does_not_wake_sub_agent():
    def boom(request):
        raise AssertionError("하위 agent를 부르면 안 된다")

    import httpx
    with request_context(T, 0, "main", PROC):
        _cancel()
        with pytest.raises(cancel.RequestCancelled):
            call_agent("db", "수율", transport=httpx.MockTransport(boom))


def test_server_returns_cancelled_even_if_handler_swallows():
    def swallowing(req):
        _cancel(req.trace_id)
        try:
            cancel.raise_if_cancelled()
        except Exception:  # noqa: BLE001 - 일부 handler처럼 예외를 삼킨다
            pass
        return AgentResponse.ok("반쯤 된 결과")

    c = TestClient(make_app("db", swallowing))
    r = c.post("/v1/invoke", json={"task": "t", "trace_id": T, "depth": 1, "user": PROC.model_dump()}).json()
    assert (r["status"], r["error_kind"]) == ("error", "cancelled")
    end = [e for e in pg.read(T) if e["kind"] == "end" and e["step"] == "agent"][-1]
    assert end["status"] == "cancelled" and "취소됨" in end["label"]


def test_server_rejects_already_cancelled_request():
    called = []
    _cancel()
    c = TestClient(make_app("db", lambda req: called.append(1) or AgentResponse.ok("x")))
    r = c.post("/v1/invoke", json={"task": "t", "trace_id": T, "depth": 1}).json()
    assert r["error_kind"] == "cancelled" and called == []


# ---------------- 프로세스 · SQL ----------------
def test_run_process_normal_and_cancel():
    with request_context(T, 1, "analysis", PROC):
        p = cancel.run_process([sys.executable, "-c", "print(input())"], input="hi", text=True, timeout=30)
        assert p.returncode == 0 and p.stdout.strip() == "hi"
        _cancel()
        t0 = time.perf_counter()
        with pytest.raises(cancel.RequestCancelled):
            cancel.run_process([sys.executable, "-c", "import time; time.sleep(30)"], text=True, timeout=60)
        assert time.perf_counter() - t0 < 10


def test_run_process_timeout_like_subprocess_run():
    import subprocess
    with request_context(T, 1, "analysis", PROC), pytest.raises(subprocess.TimeoutExpired):
        cancel.run_process([sys.executable, "-c", "import time; time.sleep(30)"], text=True, timeout=1)


def test_long_sql_stops_on_cancel(tmp_path):
    from agents.db_agent.executor import run_query

    db = tmp_path / "x.db"
    sqlite3.connect(db).close()
    heavy = "WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM c WHERE n < 100000000) SELECT count(*) FROM c"
    with request_context(T, 1, "db", PROC):
        _cancel()
        t0 = time.perf_counter()
        with pytest.raises(cancel.RequestCancelled):
            run_query(db, heavy, None, timeout_s=60, max_rows=10)
        assert time.perf_counter() - t0 < 5


# ---------------- Main · 화면 ----------------
class FakeModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class CancellingModel(FakeModel):
    """첫 호출에서 사용자가 '중단'을 누른 것처럼 표시를 남기고 DB agent 호출을 요청한다."""

    def _generate(self, messages, *args, **kwargs):
        from contracts.context import _trace_id
        _cancel(_trace_id.get())
        return super()._generate(messages, *args, **kwargs)


def test_main_answers_cancelled_and_session_keeps_working():
    from langgraph.checkpoint.memory import InMemorySaver

    from agents.main_agent import server as ms
    from agents.main_agent.agent import build_agent

    replies = iter([AIMessage(content="", tool_calls=[{"name": "call_db_agent", "args": {"task": "수율"}, "id": "t1"}])])
    agent = build_agent(model=CancellingModel(messages=replies), checkpointer=InMemorySaver())
    out = ms.handle_chat("지난주 수율 원인", session_id="s-cx", agent=agent, user=PROC, trace_id=T)
    assert out["answer"].startswith(cancel.CANCELLED_MESSAGE)
    assert out["artifacts"] == [] and out["suggestions"] == [] and out["notes"] == []  # 중간 결과 버튼 없음
    assert any(e.get("status") == "cancelled" for e in pg.read(T) if e["step"] == "agent")

    # 같은 세션의 다음 질문은 정상 (끊긴 도구 호출은 memory_repair가 정리)
    agent2 = build_agent(model=FakeModel(messages=iter([AIMessage(content="다음 답")])),
                         checkpointer=agent.checkpointer)
    out2 = ms.handle_chat("다시", session_id="s-cx", agent=agent2, user=PROC)
    assert out2["answer"] == "다음 답"


def test_session_memo_marks_cancelled_turn(monkeypatch):
    from agents.main_agent import session as ss
    monkeypatch.setattr(ss, "artifact_exists", lambda aid: True)

    s = ss.Session("s-memo")
    s.register([{"kind": "result", "id": "res_old"}])
    s.record_turn("LT1120 수율", [{"agent": "db", "task": "LT1120 수율 조회", "refs": [], "status": "ok"}])
    s.register([{"kind": "result", "id": "res_half"}])  # 취소된 턴에서 받은 중간 결과
    s.record_turn("지난주 원인 분석", [{"agent": "db", "task": "지난주 웨이퍼 조회", "refs": [], "status": "ok"}],
                  cancelled=True)
    memo = s.memo(3)
    assert "res_old" in memo and "res_half" not in memo  # 중간 산출물은 이어 쓰지 않는다
    assert "취소" in memo and "지난주 원인 분석" in memo
    assert "LT1120 수율 조회" in memo and "지난주 웨이퍼 조회" not in memo  # 직전 지시문은 취소 안 된 턴 기준
    ss.save_session(s)
    assert ss._load("s-memo").turns[-1].cancelled  # 재시작 후에도 유지


def test_web_cancel_api():
    from web.app import app
    c = TestClient(app)
    assert c.post(f"/api/cancel/{T}", json={"user_id": "proc01"}).status_code == 404  # 아직 시작 안 함
    cancel.register_owner(T, "proc01")
    assert c.post(f"/api/cancel/{T}", json={"user_id": "circuit01"}).status_code == 403
    assert c.post("/api/cancel/bad..id", json={"user_id": "proc01"}).status_code == 400
    r = c.post(f"/api/cancel/{T}", json={"user_id": "proc01"})
    assert r.status_code == 200 and cancel.is_cancelled(T)
    assert any(e.get("tool") == "cancel" for e in th.read_audit(trace_id=T))
