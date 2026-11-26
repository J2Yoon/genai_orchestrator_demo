"""M-4 접수·조회 (LLM 없음) — docs/async_chat_plan.md."""
import threading
import time

from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from agents.main_agent import server as ms
from agents.main_agent.agent import build_agent
from contracts import results
from contracts.schemas import UserInfo

PROC = UserInfo(user_id="proc01", dept="공정설계")


class GateModel(GenericFakeChatModel):
    gate: object = None

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, *args, **kwargs):
        if self.gate is not None:
            self.gate.wait(10)
        return super()._generate(messages, *args, **kwargs)


def _agent(text, gate=None, saver=None):
    return build_agent(model=GateModel(messages=iter([AIMessage(content=text)]), gate=gate), checkpointer=saver or InMemorySaver())


def _wait_status(trace, status="done", secs=10):
    t0 = time.time()
    while time.time() - t0 < secs:
        rec = results.read(trace)
        if rec and rec.get("status") == status:
            return rec
        time.sleep(0.05)
    raise AssertionError(f"{trace}: {results.read(trace)}")


# ---------------- 결과 저장소 ----------------
def test_store_roundtrip_and_bad_trace():
    results.write("tr-00000000a1", {"status": "running", "user_id": "u"})
    results.update("tr-00000000a1", status="done", result={"answer": "x"})
    assert results.read("tr-00000000a1") == {"status": "done", "user_id": "u", "result": {"answer": "x"}}
    assert results.read("../etc") is None and results.path_for("a/b") is None


def test_running_marked_lost_on_startup():
    results.write("tr-00000000a2", {"status": "running"})
    results.write("tr-00000000a3", {"status": "done"})
    assert results.mark_running_lost() == 1
    assert results.read("tr-00000000a2")["status"] == "lost" and results.read("tr-00000000a3")["status"] == "done"


# ---------------- Main 접수 ----------------
def test_submit_returns_immediately_then_done():
    gate = threading.Event()
    t0 = time.perf_counter()
    sub = ms.submit_chat("안녕", "s-as1", agent=_agent("안녕하세요.", gate), user=PROC, trace_id="tr-00000000b1")
    assert sub == {"status": "accepted", "trace_id": "tr-00000000b1", "session_id": "s-as1"}
    assert time.perf_counter() - t0 < 2  # 모델이 멈춰 있어도 바로 접수
    assert results.read("tr-00000000b1")["status"] == "running"
    gate.set()
    rec = _wait_status("tr-00000000b1")
    assert rec["result"]["answer"] == "안녕하세요." and rec["user_id"] == "proc01"
    assert "s-as1" not in ms._session_locks  # 끝나면 잠금 해제


def test_same_session_second_submit_is_busy():
    gate = threading.Event()
    ms.submit_chat("첫", "s-as2", agent=_agent("첫 답", gate), user=PROC, trace_id="tr-00000000b2")
    sub = ms.submit_chat("둘", "s-as2", agent=_agent("둘 답"), user=PROC, trace_id="tr-00000000b3")
    assert sub["status"] == "done" and sub["result"]["status"] == "busy"
    gate.set()
    _wait_status("tr-00000000b2")


def test_job_exception_recorded_as_error(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(ms, "_handle_chat", boom)
    ms.submit_chat("q", "s-as3", user=PROC, trace_id="tr-00000000b4")
    assert _wait_status("tr-00000000b4", "error")["error"] == "RuntimeError"
    t0 = time.time()
    while "s-as3" in ms._session_locks and time.time() - t0 < 5:
        time.sleep(0.05)
    assert "s-as3" not in ms._session_locks


def test_sync_chat_and_submit_same_shape():
    sync = ms.handle_chat("안녕", "s-as4", agent=_agent("안녕하세요."), user=PROC)
    ms.submit_chat("안녕", "s-as5", agent=_agent("안녕하세요."), user=PROC, trace_id="tr-00000000b5")
    asyn = _wait_status("tr-00000000b5")["result"]
    assert set(sync) == set(asyn)


# ---------------- 웹 조회 ----------------
def _web():
    from web.app import app
    return TestClient(app)


def test_web_result_owner_and_states():
    c = _web()
    results.write("tr-00000000c1", {"status": "running", "user_id": "proc01", "started": time.time()})
    assert c.post("/api/result/tr-00000000c1", json={"user_id": "circuit01"}).status_code == 403
    assert c.post("/api/result/tr-00000000c9", json={"user_id": "proc01"}).status_code == 404
    assert c.post("/api/result/bad..x", json={"user_id": "proc01"}).status_code == 400
    t0 = time.perf_counter()
    r = c.post("/api/result/tr-00000000c1", json={"user_id": "proc01", "wait": 0.5}).json()
    assert r["status"] == "running" and 0.4 < time.perf_counter() - t0 < 3  # 롱 폴링으로 기다렸다가 빈 응답
    results.update("tr-00000000c1", status="done", result={"trace_id": "tr-00000000c1", "answer": "답", "limits": []})
    r = c.post("/api/result/tr-00000000c1", json={"user_id": "proc01"}).json()
    assert r["status"] == "done" and r["result"]["answer"] == "답" and r["result"]["mode"] == "main"


def test_web_result_stale_running_is_lost():
    from web.app import RESULT_STALE_S
    results.write("tr-00000000c2", {"status": "running", "user_id": "proc01", "started": time.time() - RESULT_STALE_S - 1})
    assert _web().post("/api/result/tr-00000000c2", json={"user_id": "proc01"}).json()["status"] == "lost"
