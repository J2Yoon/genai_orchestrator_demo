"""Main agent 설정값 (plan.md 3.5). 모두 환경변수로 바꿀 수 있다."""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class MainSettings:
    max_subcalls: int  # 요청(턴)당 하위 agent 호출 상한
    recursion_limit: int
    max_clarify: int  # 같은 질문에 대한 연속 되묻기 허용 횟수
    request_budget: int  # 요청 전체 시간 예산(초). 웹 타임아웃(600초)보다 짧게
    answer_reserve: int = 45  # 예산 중 최종 답 작성 몫(초) — 하위 호출이 이 시간을 쓰지 못하게 (B40)
    min_subcall: int = 20  # 남은 시간이 이보다 짧으면 하위 호출을 하지 않는다(초)
    memory: str = "checkpoint"  # 대화 잇기: checkpoint(LangGraph) | qa(질의응답 기록에서 최근 턴) — T3 실험
    qa_turns: int = 6  # qa 모드에서 넣을 최근 턴 수
    memory_fresh_min: int = 30  # 앞 조회가 이보다 오래면 기억으로 답하지 말고 다시 조회 (T6)
    db_passthrough: bool = True  # DB agent에 사용자 질문 원문을 그대로 (T5 Part 2). 끄려면 MAIN_DB_PASSTHROUGH=0
    answer_check: bool = True  # 최종 답의 숫자·단계 상태 대조 (docs/main_answer_check_plan.md). 끄려면 MAIN_ANSWER_CHECK=0


def get_main_settings() -> MainSettings:
    return MainSettings(
        max_subcalls=int(os.getenv("MAIN_MAX_SUBCALLS", 4)),
        recursion_limit=int(os.getenv("MAIN_RECURSION_LIMIT", 12)),
        max_clarify=int(os.getenv("MAIN_MAX_CLARIFY", 2)),
        request_budget=int(os.getenv("MAIN_REQUEST_BUDGET", 540)),
        answer_reserve=int(os.getenv("MAIN_ANSWER_RESERVE", 45)),
        min_subcall=int(os.getenv("MAIN_MIN_SUBCALL", 20)),
        memory=os.getenv("MAIN_MEMORY", "checkpoint").strip().lower(),
        qa_turns=int(os.getenv("MAIN_QA_TURNS", 6)),
        memory_fresh_min=int(os.getenv("MAIN_MEMORY_FRESH_MIN", 30)),
        db_passthrough=os.getenv("MAIN_DB_PASSTHROUGH", "1").strip().lower() in ("1", "true", "yes", "on"),
        answer_check=os.getenv("MAIN_ANSWER_CHECK", "1").strip().lower() in ("1", "true", "yes", "on"),
    )
