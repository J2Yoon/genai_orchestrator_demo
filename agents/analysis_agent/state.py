"""요청 1건 동안 분석 툴들이 공유하는 상태 (contextvar). 무상태 원칙: 요청이 끝나면 버린다."""
import contextvars
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterator


@dataclass
class DataItem:
    data_id: str
    source: str  # "db" | "python"
    description: str
    rows: int
    columns: list[str]


@dataclass
class AnalysisState:
    trace_id: str = ""
    started: float = field(default_factory=time.perf_counter)
    db_calls: int = 0
    python_runs: int = 0
    skills_read: list[str] = field(default_factory=list)
    docs_searched: list[str] = field(default_factory=list)
    data: dict[str, DataItem] = field(default_factory=dict)  # 이번 요청에서 쓸 수 있는 data_id
    evidence_text: list[str] = field(default_factory=list)  # DB·계산 툴이 돌려준 원문 (숫자·이름 대조용)
    db_text: list[str] = field(default_factory=list)  # DB 결과 원문만 (skill·문서 예시 제외) — 센서를 실제로 조회했나 판단용 (v1.3)
    db_missing_info: str = ""  # DB가 [정보 부족]을 줬고 보완하지 못한 경우 그 내용
    db_system_errors: list[str] = field(default_factory=list)  # DB 호출이 시스템 오류로 끝난 원인 코드들 (B47)
    db_unreachable: str = ""  # DB agent에 닿지 못한 원인 코드 — 있으면 이 요청에서는 DB를 더 부르지 않는다 (B47)
    analysis_ids: list[str] = field(default_factory=list)
    charts: list[tuple[str, str]] = field(default_factory=list)  # (chart_id, title)
    db_notes: list = field(default_factory=list)  # DB agent가 돌려준 판단 근거(TraceNote) — 그대로 이어서 전달 (U0)
    docs_found: list[str] = field(default_factory=list)  # 검색에서 실제로 나온 사내 문서 ID (U0)
    id_fixes: list[str] = field(default_factory=list)  # 저장 때 이름 → ID로 바꾼 내역 (Q1 B37·B39) — 판단 근거 '검증'
    unverified: list[str] = field(default_factory=list)  # 보완 후에도 계산 출력에서 확인 안 된 숫자 (Q1 B36)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)  # 동시 도구 호출용

    def elapsed(self) -> float:
        return time.perf_counter() - self.started

    def evidence(self) -> str:
        return "\n".join(self.evidence_text)


_state: contextvars.ContextVar[AnalysisState | None] = contextvars.ContextVar("analysis_state", default=None)


def current() -> AnalysisState:
    s = _state.get()
    if s is None:
        s = AnalysisState()
        _state.set(s)
    return s


@contextmanager
def analysis_state(trace_id: str = "") -> Iterator[AnalysisState]:
    s = AnalysisState(trace_id=trace_id)
    token = _state.set(s)
    try:
        yield s
    finally:
        _state.reset(token)
