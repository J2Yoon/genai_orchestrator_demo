"""Main 에이전트: LangChain create_agent + checkpointer (대화 기억은 main에만)."""
import os
import sqlite3
from functools import lru_cache

from langchain.agents import create_agent
from langchain_anthropic import ChatAnthropic
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver

from agents.main_agent.prompts import build_system_prompt
from agents.main_agent.tools import build_tools
from contracts.config import TIMEOUTS, get_settings
from contracts.llm_cache import agent_middleware
from contracts.tool_hooks import tool_hook_middleware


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
        # 도구 실행 전 권한 확인(부서별) + 감사 로그 / 프롬프트 캐싱(시스템 프롬프트·도구·앞선 대화)
        middleware=[tool_hook_middleware("main"), *agent_middleware()],
    )


def persistent_checkpointer() -> SqliteSaver:
    """대화 기억을 파일에 저장한다 → Main을 재시작해도 같은 session_id의 대화가 이어진다.
    (2026-11-25: 메모리 저장(InMemorySaver)이라 재시작하면 대화가 사라져, 사용자가 앞서 말한 Lot을 잊은 문제)"""
    path = get_settings().shared_dir / "main_memory.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    return SqliteSaver(sqlite3.connect(str(path), check_same_thread=False))


@lru_cache(maxsize=1)
def get_agent():
    return build_agent(checkpointer=persistent_checkpointer())


@lru_cache(maxsize=1)
def get_stateless_agent():
    """실험(MAIN_MEMORY=qa, T3 5-1): 대화 기억을 checkpoint가 아니라 질의응답 기록에서 매 턴 넣는다."""
    return create_agent(
        model=make_model(), tools=build_tools(), system_prompt=build_system_prompt(today()),
        middleware=[tool_hook_middleware("main"), *agent_middleware()],
    )
