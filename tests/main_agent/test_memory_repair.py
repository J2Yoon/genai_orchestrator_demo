"""B38: 도구 호출 중에 끊긴 대화 기억 복구 — 재현 (LLM 없음).

실제 사고: '특정 제품만으로 D1X' 턴에서 Main이 DB agent 호출(tool_use)을 시작한 직후 서버가 재시작되어,
기억에 tool_use만 남고 결과가 없었다 → 그 세션의 이후 모든 질문이 Claude API 400으로 1초 만에 실패.
"""
import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from agents.main_agent import server as ms
from agents.main_agent.agent import build_agent
from agents.main_agent.memory_repair import dangling, repair


class StrictFakeModel(GenericFakeChatModel):
    """Claude API처럼: 결과 없는 tool_use가 있으면 거절한다."""

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, *args, **kwargs):
        if dangling(messages):
            raise ValueError("messages.8: `tool_use` ids were found without `tool_result` blocks immediately after")
        return super()._generate(messages, *args, **kwargs)


def broken_agent(replies):
    agent = build_agent(model=StrictFakeModel(messages=iter([AIMessage(content=r) for r in replies])),
                        checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "s-broken"}}
    # 끊긴 턴을 그대로 만든다: 사용자 질문 → 도구 호출(결과 없음)
    agent.update_state(config, {"messages": [
        HumanMessage("최근 1주일 수율 떨어진 lot"), AIMessage(content="좋아요"),
        HumanMessage("특정 제품만으로 D1X"),
        AIMessage(content="알겠습니다!", tool_calls=[{"name": "call_db_agent", "args": {"task": "D1X Lot 수율"}, "id": "toolu_x"}]),
    ]}, as_node="model")
    return agent, config


def test_broken_memory_fails_without_repair():
    agent, config = broken_agent(["답"])
    with pytest.raises(ValueError, match="tool_result"):
        agent.invoke({"messages": [{"role": "user", "content": "다시"}]}, config=config)


def test_repair_removes_only_the_dangling_call():
    agent, config = broken_agent(["답"])
    assert repair(agent, config) == 1
    msgs = agent.get_state(config).values["messages"]
    assert [m.type for m in msgs] == ["human", "ai", "human"] and not dangling(msgs)  # 사용자 질문은 남김
    assert repair(agent, config) == 0  # 고칠 게 없으면 아무것도 안 함


def test_handle_chat_recovers_the_session():
    agent, config = broken_agent(["D1X Lot 목록입니다."])
    out = ms.handle_chat("최근 일주일 D1X 수율이 크게 떨어진 LOT 보여줘", session_id="s-broken", agent=agent)
    assert out["answer"] == "D1X Lot 목록입니다."  # 실패하지 않고 답한다
    from contracts.log_utils import read_events
    assert any(e.get("session_id") == "s-broken" for e in read_events("main", event="memory_repaired"))
