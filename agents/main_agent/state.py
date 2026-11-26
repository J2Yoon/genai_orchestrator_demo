"""요청(턴) 1건 동안 툴들이 공유하는 상태 (contextvar)."""
import contextvars
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterator


@dataclass
class Step:
    """하위 agent 호출 1건. /chat 응답의 steps 항목 (평가기·웹 화면과의 약속)."""
    agent: str
    task: str  # 하위로 보낸 지시문 원문
    refs: list[str]
    status: str  # ok | missing_info | not_allowed | system | blocked
    output: str  # LLM에게 돌려준 문자열
    artifacts: list[dict]
    elapsed_ms: int
    notes: list[dict] = field(default_factory=list)  # 하위 agent가 돌려준 판단 근거 (U0)
    error: dict | None = None  # 실패 원인 {code, http, caused_by} (T4, contracts/errors.py)

    def to_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class TurnState:
    trace_id: str = ""
    session_id: str = ""
    started: float = field(default_factory=time.perf_counter)
    steps: list[Step] = field(default_factory=list)
    subcalls: int = 0  # 실제로 하위 agent에 나간 호출 수
    message: str = ""  # 이번 턴 사용자 메시지 원문 — DB agent에는 이 원문을 코드가 붙인다 (T5)

    def elapsed(self) -> float:
        return time.perf_counter() - self.started


_state: contextvars.ContextVar[TurnState | None] = contextvars.ContextVar("main_turn_state", default=None)


def current() -> TurnState:
    s = _state.get()
    if s is None:
        s = TurnState()
        _state.set(s)
    return s


@contextmanager
def turn_state(trace_id: str, session_id: str, message: str = "") -> Iterator[TurnState]:
    s = TurnState(trace_id=trace_id, session_id=session_id, message=message)
    token = _state.set(s)
    try:
        yield s
    finally:
        _state.reset(token)
