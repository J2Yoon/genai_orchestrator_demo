"""Main 에이전트: LangChain create_agent + checkpointer (대화 기억은 main에만)."""
import os
from functools import lru_cache

from langchain.agents import create_agent
from langchain_anthropic import ChatAnthropic
from langgraph.checkpoint.memory import InMemorySaver

from agents.main_agent.prompts import build_system_prompt
from agents.main_agent.tools import build_tools
from contracts.config import TIMEOUTS, get_settings


def today() -> str:
    return os.getenv("FAB_TODAY", "2026-11-24")


def make_model() -> ChatAnthropic:
    # 샘플링 파라미터·강제 tool_choice는 쓰지 않는다 (Claude 5.5 계열로 바꿔도 동작하게)
    return ChatAnthropic(model=get_settings().model("main"), max_tokens=16000, timeout=TIMEOUTS["codegen"] + 60, max_retries=1)


def build_agent(model=None, checkpointer=None):
    """model 인자는 테스트용(가짜 LLM)."""
    return create_agent(
        model=model or make_model(),
        tools=build_tools(),
        system_prompt=build_system_prompt(today()),
        checkpointer=checkpointer or InMemorySaver(),
    )


@lru_cache(maxsize=1)
def get_agent():
    return build_agent()
