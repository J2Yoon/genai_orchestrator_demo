"""Main agent 설정값 (plan.md 3.5). 모두 환경변수로 바꿀 수 있다."""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class MainSettings:
    max_subcalls: int  # 요청(턴)당 하위 agent 호출 상한
    recursion_limit: int
    max_clarify: int  # 같은 질문에 대한 연속 되묻기 허용 횟수
    request_budget: int  # 요청 전체 시간 예산(초). 웹 타임아웃(600초)보다 짧게


def get_main_settings() -> MainSettings:
    return MainSettings(
        max_subcalls=int(os.getenv("MAIN_MAX_SUBCALLS", 4)),
        recursion_limit=int(os.getenv("MAIN_RECURSION_LIMIT", 12)),
        max_clarify=int(os.getenv("MAIN_MAX_CLARIFY", 2)),
        request_budget=int(os.getenv("MAIN_REQUEST_BUDGET", 540)),
    )
