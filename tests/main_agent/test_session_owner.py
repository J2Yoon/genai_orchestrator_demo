"""B43: 다른 사용자가 같은 대화(세션)를 이어 써서, 남의 권한 거절 기억으로 Main이 스스로 거절 (LLM 없음)."""
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from agents.main_agent import server as ms
from agents.main_agent.agent import build_agent
from agents.main_agent.prompts import SYSTEM_TEMPLATE
from agents.main_agent.session import claim, get_session, reset_sessions
from contracts.schemas import UserInfo

HR = UserInfo(user_id="hr01", dept="인사")
PROC = UserInfo(user_id="proc01", dept="공정설계")


class FakeModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def _agent(text, saver):
    return build_agent(model=FakeModel(messages=iter([AIMessage(content=text)])), checkpointer=saver)


def test_claim_rules():
    assert claim("s-new", "proc01") == "s-new" and get_session("s-new").owner == "proc01"
    assert claim("s-new", "proc01") == "s-new"  # 같은 사용자 → 그대로
    other = claim("s-new", "hr01")
    assert other != "s-new" and get_session(other).owner == "hr01"  # 다른 사용자 → 새 세션
    assert claim("s-noone", None) == "s-noone" and claim("s-noone", None) == "s-noone"  # 사용자 없는 요청(평가)끼리는 그대로


def test_owner_survives_restart():
    claim("s-keep", "proc01")
    reset_sessions()
    assert get_session("s-keep").owner == "proc01" and claim("s-keep", "hr01") != "s-keep"


def test_legacy_session_without_owner_is_not_inherited():
    s = get_session("s-legacy")
    s.turns.append(type("T", (), {})())  # 대화는 있는데 주인 기록이 없는 옛 세션
    assert claim("s-legacy", "proc01") != "s-legacy"


def test_switching_user_starts_fresh_memory():
    """실제 사고 재현: 인사가 '원인 분석' 거절을 받은 세션으로 공정설계가 질문 → 새 세션·새 기억으로 처리."""
    saver = InMemorySaver()
    ms.handle_chat("지난주 원인 분석해줘", "s-b43", agent=_agent("현재 부서 권한으로는 원인 분석 기능을 사용할 수 없습니다.", saver), user=HR)
    out = ms.handle_chat("그 원인을 알아봐줘", "s-b43", agent=_agent("분석하겠습니다.", saver), user=PROC)
    assert out["session_id"] != "s-b43"
    msgs = saver.get_tuple({"configurable": {"thread_id": out["session_id"]}}).checkpoint["channel_values"]["messages"]
    assert not any("권한" in str(m.content) for m in msgs)  # 남의 거절 기억이 없다


def test_submit_also_switches_session():
    import time

    from contracts import results
    saver = InMemorySaver()
    ms.handle_chat("q", "s-b43s", agent=_agent("a", saver), user=HR)
    sub = ms.submit_chat("q2", "s-b43s", agent=_agent("b", saver), user=PROC, trace_id="tr-00000000b9")
    assert sub["session_id"] != "s-b43s"
    t0 = time.time()
    while (results.read("tr-00000000b9") or {}).get("status") != "done" and time.time() - t0 < 10:
        time.sleep(0.05)
    assert results.read("tr-00000000b9")["result"]["session_id"] == sub["session_id"]


def test_prompt_forbids_self_denial_from_memory():
    assert "권한은 매 요청마다 시스템이 판단한다" in SYSTEM_TEMPLATE
