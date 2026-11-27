"""분석 에이전트: LangChain create_agent (자유 루프) + 툴 6종."""
import os
from functools import lru_cache

from langchain.agents import create_agent
from langchain_anthropic import ChatAnthropic

from agents.analysis_agent.prompts import build_system_prompt
from agents.analysis_agent.settings import get_analysis_settings
from agents.analysis_agent.tools import build_tools
from contracts.config import get_settings
from contracts.llm_cache import agent_middleware
from contracts.tool_hooks import tool_hook_middleware


def today() -> str:
    return os.getenv("FAB_TODAY", "2026-11-24")


def make_model() -> ChatAnthropic:
    # 샘플링 파라미터·강제 tool_choice는 쓰지 않는다
    return ChatAnthropic(model=get_settings().model("analysis"), max_tokens=16000, timeout=120, max_retries=1)


def build_agent(model=None):
    return create_agent(
        model=model or make_model(),
        tools=build_tools(),
        system_prompt=build_system_prompt(today(), get_analysis_settings().default_period_days),
        middleware=[tool_hook_middleware("analysis"), *agent_middleware()],  # 권한 확인 + 감사 로그 / 프롬프트 캐싱
    )


@lru_cache(maxsize=1)
def get_agent():
    return build_agent()
