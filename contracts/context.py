"""현재 요청의 trace_id / depth / 호출 에이전트를 담는 contextvars.

server.py가 요청을 받을 때 설정하고, client.py가 하위 호출 시 꺼내 쓴다.
"""
import contextvars
import uuid
from contextlib import contextmanager
from typing import Iterator

_trace_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("trace_id", default=None)
_depth: contextvars.ContextVar[int] = contextvars.ContextVar("depth", default=0)
_agent: contextvars.ContextVar[str] = contextvars.ContextVar("agent", default="unknown")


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


@contextmanager
def request_context(trace_id: str, depth: int, agent: str) -> Iterator[None]:
    tokens = (_trace_id.set(trace_id), _depth.set(depth), _agent.set(agent))
    try:
        yield
    finally:
        _trace_id.reset(tokens[0])
        _depth.reset(tokens[1])
        _agent.reset(tokens[2])
