"""T3 질의응답 기록 DB (LLM 없음) — docs/qa_store_plan.md."""
import threading

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from agents.main_agent import server as ms
from agents.main_agent.agent import build_agent
from agents.main_agent.tools import build_tools
from contracts import qa_store
from contracts.schemas import UserInfo

PROC = UserInfo(user_id="proc01", dept="공정설계")


class FakeModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


SEEN: list = []  # SpyModel이 받은 메시지 (pydantic 필드가 아니라 모듈 변수에)


class SpyModel(FakeModel):
    """받은 메시지를 기록 (qa 모드에서 지난 턴이 들어갔는지 보려고)."""

    def _generate(self, messages, *args, **kwargs):
        SEEN.append([(m.type, m.content) for m in messages])
        return super()._generate(messages, *args, **kwargs)


# ---------------- 저장소 ----------------
def test_turn_lifecycle_and_lost():
    qa_store.start_turn("tr-00000000e1", "s1", "proc01", "공정설계", "질문 👍")
    assert qa_store.turn("tr-00000000e1")["status"] == "running"
    qa_store.finish_turn("tr-00000000e1", answer="답", status="ok", route=["db"], freshness={"today": "2026-11-24"},
                         llm_calls=2, input_tokens=10, output_tokens=5, elapsed_s=1.2)
    t = qa_store.turn("tr-00000000e1")
    assert (t["status"], t["answer"], t["route"], t["freshness"], t["question"]) == \
        ("ok", "답", ["db"], {"today": "2026-11-24"}, "질문 👍")
    qa_store.start_turn("tr-00000000e2", "s1", "proc01", None, "끊길 질문")
    assert qa_store.mark_running_lost() == 1 and qa_store.turn("tr-00000000e2")["status"] == "lost"


def test_feedback_upsert_keeps_created():
    qa_store.set_feedback("tr-00000000e3", "proc01", "up", [], "")
    first = qa_store.get_feedback("tr-00000000e3")
    qa_store.set_feedback("tr-00000000e3", "proc01", "down", ["slow"], "느림")
    r = qa_store.get_feedback("tr-00000000e3")
    assert (r["rating"], r["reasons"], r["comment"]) == ("down", ["slow"], "느림")
    assert r["created_at"] == first["created_at"] and r["updated_at"] >= first["updated_at"]


def test_concurrent_writes():
    def work(i):
        t = f"tr-{i:010d}"
        qa_store.start_turn(t, "s-c", "u", None, f"q{i}")
        qa_store.finish_turn(t, answer=f"a{i}", status="ok")
    ths = [threading.Thread(target=work, args=(i,)) for i in range(20)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert len(qa_store.recent_turns("s-c", 50)) == 20


def test_recent_turns_only_answered_in_order():
    for i, st in enumerate(["ok", "cancelled", "ok", "error"]):
        t = f"tr-00000001{i:02d}"
        qa_store.start_turn(t, "s-r", "u", None, f"q{i}")
        qa_store.finish_turn(t, answer=f"a{i}", status=st)
    assert [r["question"] for r in qa_store.recent_turns("s-r")] == ["q0", "q2"]
    assert [r["question"] for r in qa_store.recent_turns("s-r", 1)] == ["q2"]


def test_mysql_ddl_uses_mediumtext_and_utf8mb4():
    from sqlalchemy.dialects import mysql
    from sqlalchemy.schema import CreateTable
    ddl = str(CreateTable(qa_store.qa_turn).compile(dialect=mysql.dialect()))
    assert "answer MEDIUMTEXT" in ddl and "utf8mb4" in ddl and "trace_id VARCHAR(80)" in ddl


# ---------------- Main 연결 ----------------
def test_main_records_turn_with_header_fields():
    agent = build_agent(model=FakeModel(messages=iter([AIMessage(content="안녕하세요.")])), checkpointer=InMemorySaver())
    out = ms.handle_chat("안녕", session_id="s-m1", agent=agent, user=PROC, trace_id="tr-00000000e4")
    t = qa_store.turn(out["trace_id"])
    assert (t["status"], t["question"], t["answer"], t["user_id"], t["dept"]) == ("ok", "안녕", "안녕하세요.", "proc01", "공정설계")
    assert t["finished_at"] is not None and t["route"] == []


def test_busy_is_not_a_turn():
    gate = threading.Event()

    class Slow(FakeModel):
        def _generate(self, *a, **k):
            gate.wait(10)
            return super()._generate(*a, **k)

    slow = build_agent(model=Slow(messages=iter([AIMessage(content="첫")])), checkpointer=InMemorySaver())
    th = threading.Thread(target=lambda: ms.handle_chat("첫", "s-m2", agent=slow, user=PROC, trace_id="tr-00000000e5"))
    th.start()
    import time
    time.sleep(0.5)
    busy = ms.handle_chat("둘", "s-m2", user=PROC, trace_id="tr-00000000e6")
    gate.set()
    th.join(10)
    assert busy["status"] == "busy" and qa_store.turn("tr-00000000e6") is None


def test_db_failure_does_not_block_answer(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(qa_store, "start_turn", boom)
    monkeypatch.setattr(qa_store, "finish_turn", boom)
    agent = build_agent(model=FakeModel(messages=iter([AIMessage(content="답")])), checkpointer=InMemorySaver())
    assert ms.handle_chat("q", "s-m3", agent=agent, user=PROC)["answer"] == "답"


# ---------------- 실험: MAIN_MEMORY=qa ----------------
def test_qa_mode_feeds_previous_turns_without_checkpoint(monkeypatch):
    monkeypatch.setenv("MAIN_MEMORY", "qa")
    SEEN.clear()

    def stateless(text):
        return create_agent(model=SpyModel(messages=iter([AIMessage(content=text)])), tools=build_tools(), system_prompt="s")

    ms.handle_chat("LT1120-02 Lot 수율 알려줘", "s-qa", agent=stateless("LT1120-02 수율은 91.34%입니다."), user=PROC)
    ms.handle_chat("취소될 질문", "s-qa", agent=stateless("x"), user=PROC, trace_id="tr-00000000e7")
    qa_store.finish_turn("tr-00000000e7", answer="취소", status="cancelled")  # 취소 턴은 넣지 않아야 한다
    out = ms.handle_chat("그 Lot 웨이퍼 수는?", "s-qa", agent=stateless("25장입니다."), user=PROC)
    assert out["answer"] == "25장입니다."
    last = SEEN[-1]
    texts = [c for _, c in last]
    assert ("human", "LT1120-02 Lot 수율 알려줘") in last and ("ai", "LT1120-02 수율은 91.34%입니다.") in last
    assert "취소될 질문" not in " ".join(map(str, texts))
    assert last[-1][0] == "human" and "그 Lot 웨이퍼 수는?" in last[-1][1]
