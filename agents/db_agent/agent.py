"""② SQL 에이전트: LangChain create_agent (자유 루프) + 툴 5종 (plan.md 2장).

모델 주의 (Claude 5.5 계열):
- temperature 등 샘플링 파라미터를 보내지 않는다 (non-default 값은 400)
- 사고(thinking)는 adaptive가 기본 → 그대로 둔다
"""
import os
from datetime import date
from functools import lru_cache

from langchain.agents import create_agent
from langchain_anthropic import ChatAnthropic

from agents.db_agent.knowledge import get_knowledge
from agents.db_agent.prompts import build_system_prompt
from agents.db_agent.tools import TOOLS
from contracts.config import TIMEOUTS, get_settings
from contracts.llm_cache import agent_middleware
from contracts.tool_hooks import tool_hook_middleware


def today() -> str:
    """평가·데모 재현성을 위해 FAB_TODAY로 고정 가능 (기본: mock 기준일 2026-11-24)."""
    return os.getenv("FAB_TODAY", "2026-11-24") or date.today().isoformat()


def make_model(model_env_agent: str = "db") -> ChatAnthropic:
    return ChatAnthropic(
        model=get_settings().model(model_env_agent),
        max_tokens=16000,
        timeout=TIMEOUTS["db"],
        max_retries=1,
    )


@lru_cache(maxsize=4)
def _build(knowledge_id: int, today_str: str):
    system = build_system_prompt(get_knowledge().prompt_block(), today_str)
    return create_agent(model=make_model("db"), tools=TOOLS, system_prompt=system,
                        middleware=[tool_hook_middleware("db"), *agent_middleware()])  # 권한 확인 + 감사 로그 / 프롬프트 캐싱


def get_agent():
    """지식 파일이 바뀌면(get_knowledge가 새 객체) 에이전트를 다시 만든다."""
    return _build(id(get_knowledge()), today())
