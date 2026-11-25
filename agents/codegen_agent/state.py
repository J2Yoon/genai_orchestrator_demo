"""요청 1건 동안 공유하는 상태 (contextvar). 무상태 원칙: 요청이 끝나면 버린다."""
import contextvars
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterator


@dataclass
class CodegenState:
    trace_id: str = ""
    started: float = field(default_factory=time.perf_counter)
    db_calls: int = 0
    db_tasks: list[str] = field(default_factory=list)
    fix_attempts: int = 0
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def elapsed(self) -> float:
        return time.perf_counter() - self.started


_state: contextvars.ContextVar[CodegenState | None] = contextvars.ContextVar("codegen_state", default=None)


def current() -> CodegenState:
    s = _state.get()
    if s is None:
        s = CodegenState()
        _state.set(s)
    return s


@contextmanager
def codegen_state(trace_id: str = "") -> Iterator[CodegenState]:
    s = CodegenState(trace_id=trace_id)
    token = _state.set(s)
    try:
        yield s
    finally:
        _state.reset(token)
