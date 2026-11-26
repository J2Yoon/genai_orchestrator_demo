"""요청 1건 동안 툴들이 공유하는 상태 (contextvar). 무상태 원칙: 요청이 끝나면 버린다."""
import contextvars
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterator

import pandas as pd


@dataclass
class Attempt:
    tool: str
    sql: str
    kind: str  # "ok" | "empty" | 오류 종류
    message: str
    elapsed_ms: int
    rows: int = 0


@dataclass
class RequestState:
    trace_id: str = ""
    started: float = field(default_factory=time.perf_counter)
    probe_count: int = 0
    sql_failures: int = 0
    empty_rechecked: bool = False
    stopped: str = ""  # 비어 있지 않으면 중단 사유
    safety_violation: str = ""  # 안전 위반 → not_allowed 응답
    attempts: list[Attempt] = field(default_factory=list)
    last_ok_sql: str = ""
    last_ok_df: pd.DataFrame | None = None
    last_ok_source: str = ""  # "run_sql" | "run_template:{name}"
    last_ok_params: dict | None = None  # 정형 쿼리의 매개변수 값 (판단 근거의 조건에 씀 — U0)
    raw_days: float = 0.0  # 이 요청에서 기간으로 조회한 원시 데이터 일수 누적 (R2, B35 — 나눠 조회 방지)

    def elapsed(self) -> float:
        return time.perf_counter() - self.started


_state: contextvars.ContextVar[RequestState | None] = contextvars.ContextVar("db_request_state", default=None)


def current() -> RequestState:
    s = _state.get()
    if s is None:  # 테스트 등에서 컨텍스트 없이 툴을 부를 때
        s = RequestState()
        _state.set(s)
    return s


@contextmanager
def request_state(trace_id: str = "") -> Iterator[RequestState]:
    s = RequestState(trace_id=trace_id)
    token = _state.set(s)
    try:
        yield s
    finally:
        _state.reset(token)
