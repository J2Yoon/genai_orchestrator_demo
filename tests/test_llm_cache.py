"""프롬프트 캐싱 (LLM 없음) — docs/prompt_cache_plan.md."""
from types import SimpleNamespace

from contracts import llm_cache as lc


def test_setting_turns_middleware_on_and_off(monkeypatch):
    monkeypatch.delenv("LLM_PROMPT_CACHE", raising=False)
    assert lc.enabled() and len(lc.agent_middleware()) == 1  # 기본 켜짐
    monkeypatch.setenv("LLM_PROMPT_CACHE", "0")
    assert not lc.enabled() and lc.agent_middleware() == []


def test_caching_middleware_adds_no_graph_node(monkeypatch):  # B34와 같은 검사: 노드 훅은 recursion_limit 단계를 더 쓴다
    from langchain.agents.middleware import AgentMiddleware
    monkeypatch.delenv("LLM_PROMPT_CACHE", raising=False)
    mw = type(lc.agent_middleware()[0])
    for hook in ("before_model", "after_model", "before_agent", "after_agent"):
        assert getattr(mw, hook) is getattr(AgentMiddleware, hook), hook


def test_system_message_marks_only_real_models(monkeypatch):
    monkeypatch.delenv("LLM_PROMPT_CACHE", raising=False)
    real = lc.system_message("긴 프롬프트")
    assert real["content"] == [{"type": "text", "text": "긴 프롬프트", "cache_control": {"type": "ephemeral"}}]
    assert lc.system_message("긴 프롬프트", real_model=False) == {"role": "system", "content": "긴 프롬프트"}  # 가짜 모델엔 예전 형태
    monkeypatch.setenv("LLM_PROMPT_CACHE", "0")
    assert lc.system_message("긴 프롬프트")["content"] == "긴 프롬프트"


def test_cache_tokens():
    assert lc.cache_tokens(None) == (0, 0) and lc.cache_tokens({"input_tokens": 10}) == (0, 0)
    assert lc.cache_tokens({"input_token_details": {"cache_read": 900}}) == (900, 0)
    assert lc.cache_tokens({"input_token_details": {"cache_creation": 1200, "cache_read": None}}) == (0, 1200)
    assert lc.cache_tokens({"input_token_details": {"cache_read": 1, "ephemeral_5m_input_tokens": 40, "ephemeral_1h_input_tokens": 2}}) == (1, 42)
    msgs = [SimpleNamespace(type="ai", usage_metadata={"input_token_details": {"cache_read": 5, "cache_creation": 7}}),
            SimpleNamespace(type="tool", usage_metadata=None),
            SimpleNamespace(type="ai", usage_metadata={"input_token_details": {"cache_read": 3}})]
    assert lc.cache_tokens_of(msgs) == (8, 7)


def test_system_prompts_are_stable_within_a_day():
    """캐시는 앞부분이 글자까지 같아야 맞는다 — 같은 날 두 번 만들어도 같아야 한다."""
    from agents.analysis_agent.prompts import build_system_prompt as analysis_prompt
    from agents.db_agent.knowledge import get_knowledge
    from agents.db_agent.prompts import build_system_prompt as db_prompt
    from agents.main_agent.prompts import build_system_prompt as main_prompt

    assert main_prompt("2026-11-24") == main_prompt("2026-11-24")
    assert analysis_prompt("2026-11-24", 7) == analysis_prompt("2026-11-24", 7)
    assert db_prompt(get_knowledge().prompt_block(), "2026-11-24") == db_prompt(get_knowledge().prompt_block(), "2026-11-24")


def test_agents_build_with_caching_and_fake_model(monkeypatch):
    """가짜 모델로도 경고·오류 없이 돈다 (unsupported_model_behavior=ignore)."""
    import warnings

    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    from agents.main_agent.agent import build_agent

    class Fake(GenericFakeChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    monkeypatch.delenv("LLM_PROMPT_CACHE", raising=False)
    agent = build_agent(model=Fake(messages=iter([AIMessage(content="안녕하세요")])))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        out = agent.invoke({"messages": [{"role": "user", "content": "안녕"}]}, config={"configurable": {"thread_id": "t-cache"}})
    assert out["messages"][-1].content == "안녕하세요"
