"""분석 agent 설정값 (plan.md 3.6·7장). 모두 환경변수로 바꿀 수 있다."""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class AnalysisSettings:
    db_call_limit: int  # 요청당 DB agent 호출 상한 (보완 재요청 포함)
    python_run_limit: int  # 요청당 run_python 상한
    python_timeout: int  # run_python 1회 시간(초)
    python_output_chars: int  # run_python 출력 최대 길이
    request_budget: int  # 요청 전체 예산(초). 호출자 타임아웃(300초)보다 짧게
    recursion_limit: int
    default_period_days: int  # 기간 없는 원인·추이 분석의 기본 기간
    feature_planner: bool


def get_analysis_settings() -> AnalysisSettings:
    return AnalysisSettings(
        db_call_limit=int(os.getenv("ANALYSIS_DB_CALL_LIMIT", 5)),
        python_run_limit=int(os.getenv("ANALYSIS_PYTHON_RUN_LIMIT", 8)),
        python_timeout=int(os.getenv("ANALYSIS_PYTHON_TIMEOUT", 30)),
        python_output_chars=int(os.getenv("ANALYSIS_PYTHON_OUTPUT_CHARS", 6000)),
        # 툴 호출 전에만 검사하므로 최종 답 작성 시간(30~60초)을 남겨 둔다 (호출자 타임아웃 300초)
        request_budget=int(os.getenv("ANALYSIS_REQUEST_BUDGET", 200)),
        recursion_limit=int(os.getenv("ANALYSIS_RECURSION_LIMIT", 40)),
        default_period_days=int(os.getenv("ANALYSIS_DEFAULT_PERIOD_DAYS", 14)),
        feature_planner=os.getenv("ANALYSIS_FEATURE_PLANNER", "true").lower() in ("1", "true", "on", "yes"),
    )
