"""현재 요청의 trace_id / depth / 호출 에이전트 / 사용자를 담는 contextvars.

server.py가 요청을 받을 때 설정하고, client.py가 하위 호출 시 꺼내 쓴다.
"""
import contextvars
import uuid
from contextlib import contextmanager
from typing import Iterator

from contracts.schemas import UserInfo

_trace_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("trace_id", default=None)
_depth: contextvars.ContextVar[int] = contextvars.ContextVar("depth", default=0)
_agent: contextvars.ContextVar[str] = contextvars.ContextVar("agent", default="unknown")
_user: contextvars.ContextVar[UserInfo | None] = contextvars.ContextVar("user", default=None)
_deadline: contextvars.ContextVar[float | None] = contextvars.ContextVar("deadline", default=None)  # time.monotonic() 기준 (M-7)


def remaining_time() -> float | None:
    """이 요청의 마감까지 남은 초. 마감이 없으면 None."""
    import time

    d = _deadline.get()
    return None if d is None else d - time.monotonic()


def new_trace_id() -> str:
    """main만 호출한다."""
    return "tr-" + uuid.uuid4().hex[:10]


def get_trace_id() -> str:
    tid = _trace_id.get()
    if tid is None:
        raise RuntimeError("trace_id가 설정되지 않았습니다 (request_context 밖에서 호출)")
    return tid


def get_depth() -> int:
    return _depth.get()


def get_agent() -> str:
    return _agent.get()


def get_user() -> UserInfo | None:
    return _user.get()


@contextmanager
def request_context(trace_id: str, depth: int, agent: str, user: UserInfo | None = None,
                    time_budget_s: float | None = None) -> Iterator[None]:
    import time

    deadline = time.monotonic() + time_budget_s if time_budget_s is not None else None
    tokens = (_trace_id.set(trace_id), _depth.set(depth), _agent.set(agent), _user.set(user), _deadline.set(deadline))
    try:
        yield
    finally:
        _trace_id.reset(tokens[0])
        _depth.reset(tokens[1])
        _agent.reset(tokens[2])
        _user.reset(tokens[3])
        _deadline.reset(tokens[4])
