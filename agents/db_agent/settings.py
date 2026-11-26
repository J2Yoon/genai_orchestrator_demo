"""DB agent 설정값 (plan.md 6장). 모두 환경변수로 바꿀 수 있다."""
import os
from dataclasses import dataclass


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, default))


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).lower() in ("1", "true", "on", "yes")


@dataclass(frozen=True)
class DbSettings:
    probe_limit: int  # 요청당 probe 호출 상한
    max_retries: int  # run_sql 실패 허용 횟수 (초과 시 중단)
    query_timeout: int  # 쿼리 1개 타임아웃(초)
    request_budget: int  # 요청 전체 예산(초). 호출자 60초보다 짧게
    max_rows: int  # 결과 행 상한 — 사람이 직접 묻는 조회(depth ≤ 1). 넘으면 집계 안내 (R3: 5000 → 5만)
    max_rows_agent: int  # 다른 agent(분석·코드 생성, depth ≥ 2)가 요청한 조회의 상한. 분석은 큰 데이터가 정상 (R3)
    big_scan_rows: int  # 실행 전 추정 탐색 행이 이보다 크면 '큰 조회'로 진행 표시·로그 (거절하지 않음)
    default_period_days: int
    recursion_limit: int
    feature_structurer: bool
    feature_empty_recheck: bool
    feature_result_check: bool
    allowed_tables: tuple[str, ...] | None  # None이면 스키마 yaml의 전체 테이블


def row_cap(cfg: "DbSettings", depth: int) -> int:
    """요청자에 따른 결과 행 상한 (R3). 사람이 직접(depth ≤ 1)은 max_rows, agent가 요청(depth ≥ 2)은 max_rows_agent.
    상한을 넘는 결과만 거절하고(집계 안내), 그 아래는 크기와 상관없이 저장소에 저장한 뒤 요약만 응답한다."""
    return cfg.max_rows if depth <= 1 else max(cfg.max_rows, cfg.max_rows_agent)


def get_db_settings() -> DbSettings:
    tables = os.getenv("DB_ALLOWED_TABLES")
    return DbSettings(
        probe_limit=_int("DB_PROBE_LIMIT", 8),
        max_retries=_int("DB_MAX_RETRIES", 2),
        query_timeout=_int("DB_QUERY_TIMEOUT", 30),
        request_budget=_int("DB_REQUEST_BUDGET", 50),
        max_rows=_int("DB_MAX_ROWS", 50_000),
        max_rows_agent=_int("DB_MAX_ROWS_AGENT", 1_000_000),
        big_scan_rows=_int("DB_BIG_SCAN_ROWS", 1_000_000),
        default_period_days=_int("DB_DEFAULT_PERIOD_DAYS", 7),
        recursion_limit=_int("DB_RECURSION_LIMIT", 20),
        feature_structurer=_bool("DB_FEATURE_STRUCTURER", True),
        feature_empty_recheck=_bool("DB_FEATURE_EMPTY_RECHECK", True),
        feature_result_check=_bool("DB_FEATURE_RESULT_CHECK", False),
        allowed_tables=tuple(t.strip() for t in tables.split(",")) if tables else None,
    )
