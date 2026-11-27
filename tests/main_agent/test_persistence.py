"""Main을 재시작해도 대화가 이어지는지 (2026-11-25 사용자 테스트에서 발견: 재시작 후 앞서 말한 Lot을 잊음)."""
import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from agents.main_agent import session as sess
from agents.main_agent import tools as mt
from agents.main_agent.agent import build_agent, persistent_checkpointer
from agents.main_agent.server import handle_chat
from contracts.schemas import AgentResponse


class FakeToolModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


@pytest.fixture(autouse=True)
def fake_db(monkeypatch):
    monkeypatch.setattr(mt, "call_agent", lambda *a, **k: AgentResponse.ok("[조건] LT1102-03\n```csv\nyield_pct\n90.1\n```"))
    sess.reset_sessions()


def agent_with(*msgs):
    """매번 새 체크포인터 객체 = 프로세스 재시작 흉내 (파일은 같은 것을 연다)."""
    return build_agent(model=FakeToolModel(messages=iter(msgs)), checkpointer=persistent_checkpointer())


def test_conversation_survives_restart():
    a1 = agent_with(AIMessage(content="", tool_calls=[{"name": "call_db_agent", "args": {"task": "LT1102-03 Lot 수율 조회"}, "id": "c1"}]),
                    AIMessage(content="LT1102-03 수율은 90.1%입니다."))
    handle_chat("LT1102-03 수율 알려줘", "sp1", agent=a1)

    sess.reset_sessions()  # Main 재시작: 메모리 캐시가 비고, 체크포인터 객체도 새로 만든다
    a2 = agent_with(AIMessage(content="앞서 보신 LT1102-03 기준으로 보겠습니다."))
    cfg = {"configurable": {"thread_id": "sp1"}}
    history = a2.get_state(cfg).values.get("messages", [])
    assert any("LT1102-03 수율 알려줘" in str(m.content) for m in history)  # 이전 대화가 파일에서 복원됨

    s = sess.get_session("sp1")  # 세션 기록도 파일에서 복원
    # DB에는 사용자 원문 + Main 해석이 함께 간다 (T5 Part 2 C 방식, 기본 켜짐) — 저장된 지시문도 두 칸
    from agents.main_agent.db_passthrough import INTERP_HEAD, ORIGINAL_HEAD, block
    task = s.turns[0].calls[0]["task"]
    assert len(s.turns) == 1 and block(task, ORIGINAL_HEAD) == "LT1102-03 수율 알려줘"
    assert block(task, INTERP_HEAD) == "LT1102-03 Lot 수율 조회"
    assert "LT1102-03 Lot 수율 조회" in s.memo(2)  # 메모에는 Main 해석


def test_sessions_are_separate():
    handle_chat("안녕", "sp-a", agent=agent_with(AIMessage(content="안녕하세요")))
    sess.reset_sessions()
    assert sess.get_session("sp-b").turns == []


def test_corrupt_session_file_starts_fresh():
    p = sess._path("sp-bad")
    p.write_text("{not json", encoding="utf-8")
    assert sess.get_session("sp-bad").turns == []


def test_session_id_is_sanitized_for_filename():
    assert sess._path("../../etc/passwd").name == "______etc_passwd.json"
