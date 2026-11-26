"""T6 Main이 기억으로 답하는 범위 (LLM 없음) — docs/memory_answer_plan.md."""
import time
from types import SimpleNamespace

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from agents.main_agent import memory_answer as mem
from agents.main_agent import server as ms
from agents.main_agent.agent import build_agent
from agents.main_agent.session import get_session, reset_sessions
from agents.main_agent.suggest import build as build_suggestions
from contracts.schemas import UserInfo

PROC = UserInfo(user_id="proc01", dept="공정설계")
FRESH = {"today": "2026-11-24", "data": "EDS 수율 11-25 19:15까지"}


def prior(minutes_ago, freshness=FRESH):
    return SimpleNamespace(at=time.time() - minutes_ago * 60, freshness=freshness)


# ---------------- 감지 ----------------
def test_requery_words():
    for q in ["LT1120-02 수율 다시 보여줘", "지금은 몇 %야?", "최신 값으로", "새로 조회해줘", "업데이트된 거 보여줘", "현재 값은?"]:
        assert mem.wants_requery(q), q
    for q in ["그 Lot 웨이퍼 수는?", "다시 말해서 CH-B가 문제라는 거지?", "그중 가장 최근 알람 시각은?"]:
        assert not mem.wants_requery(q), q


def test_memory_answer_needs_value_and_no_calls():
    assert mem.is_memory_answer([], "LT1120-02 Lot의 웨이퍼 수는 25장입니다.", "ok")
    assert mem.is_memory_answer([], "수율은 91.34%입니다.", "ok")
    assert not mem.is_memory_answer([], "어떤 Lot을 말씀하시나요? LT1120-02인가요?", "ok")  # ID 속 숫자만
    assert not mem.is_memory_answer([{"agent": "db"}], "91.34%", "ok")  # 이번 턴에 조회함
    assert not mem.is_memory_answer([], "91.34%", "error")


# ---------------- 표시 ----------------
def test_annotate_fresh_memory():
    fresh, warn = mem.annotate(prior(5), "그 Lot 웨이퍼 수는?", "2026-11-24", 30)
    assert fresh["from_memory"] and fresh["age_min"] == 5 and fresh["data"] == FRESH["data"] and warn is None


def test_annotate_stale_or_requery_warns():
    _, warn = mem.annotate(prior(45), "그 Lot 웨이퍼 수는?", "2026-11-24", 30)
    assert warn["code"] == "STALE_MEMORY" and "45분 전" in warn["text"] and "30분이 지난" in warn["text"]
    _, warn = mem.annotate(prior(2), "다시 보여줘", "2026-11-24", 30)
    assert "새로 조회를 요청했는데" in warn["text"]
    assert mem.annotate(None, "q", "2026-11-24", 30) == (None, None)  # 앞에 조회가 없으면 표시 안 함


def test_stale_warning_gives_requery_button():
    s = build_suggestions("그 Lot 수율", [], [], PROC, [{"kind": "못 함", "text": "x", "code": "STALE_MEMORY", "retry": True, "agent": "main"}])
    assert s[0]["label"] == "최신 데이터로 다시 조회" and "최신 데이터로 다시 조회해줘" in s[0]["prompt"]


# ---------------- 세션 메모 · 기록 ----------------
def test_turn_records_fetch_time_and_memo():
    s = get_session("s-t6")
    s.record_turn("LT1120-02 수율", [{"agent": "db", "task": "t", "refs": [], "status": "ok"}], freshness=FRESH)
    s.record_turn("그 Lot 웨이퍼 수는?", [])  # 기억 답 — 조회 아님
    assert s.last_fetch() is s.turns[0] and s.turns[0].freshness == FRESH and s.turns[1].at is None
    memo = s.memo(2, 30, requery=True)
    assert "직전 데이터 조회:" in memo and "0분 전" in memo and "[시스템] 사용자가 새로 조회하기를 원한다" in memo
    from agents.main_agent.session import save_session
    save_session(s)
    reset_sessions()
    assert get_session("s-t6").last_fetch().at == s.turns[0].at  # 재시작 후에도


# ---------------- Main 연결 ----------------
class FakeModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def test_main_marks_memory_answer(monkeypatch):
    s = get_session("s-t6m")
    s.owner = "proc01"
    s.record_turn("LT1120-02 수율", [{"agent": "db", "task": "t", "refs": [], "status": "ok"}], freshness=FRESH)
    s.turns[0].at = time.time() - 40 * 60  # 40분 전 조회
    agent = build_agent(model=FakeModel(messages=iter([AIMessage(content="앞서 조회한 결과로는 25장입니다.")])), checkpointer=InMemorySaver())
    out = ms.handle_chat("그 Lot 웨이퍼 수는?", "s-t6m", agent=agent, user=PROC)
    assert out["freshness"]["from_memory"] and out["freshness"]["age_min"] == 40
    assert out["limits"][0]["code"] == "STALE_MEMORY"
    assert any(x["label"] == "최신 데이터로 다시 조회" for x in out["suggestions"])


def test_no_mark_for_greeting():
    agent = build_agent(model=FakeModel(messages=iter([AIMessage(content="안녕하세요.")])), checkpointer=InMemorySaver())
    out = ms.handle_chat("안녕", "s-t6g", agent=agent, user=PROC)
    assert out["freshness"] is None and out["limits"] == []
