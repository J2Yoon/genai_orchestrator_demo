"""① 분석 계획 (plan.md 3.2, 원본 improvement-notes 2장).

DB를 한 번도 부르기 전에 LLM 1회로 계획을 세우고, 코드가 판정한다:
  - missing 있음 → missing_info 반환 (에이전트·DB 호출 없음). 분석 agent는 무상태라,
    DB를 여러 번 부른 뒤에 정보 부족이 나오면 다시 호출될 때 그 작업이 모두 버려지기 때문.
  - 그 외 → 계획을 지시문에 붙여 분석 에이전트 호출 (skill 선택·데이터 목록을 미리 정해 호출 수를 줄인다)
"""
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from contracts.config import get_settings

SkillName = Literal["root_cause_commonality", "sensor_threshold", "defect_pattern", "event_impact", "yield_trend",
                    "sensor_correlation"]


class PlanPeriod(BaseModel):
    start: str = Field(description="YYYY-MM-DD (포함)")
    end: str = Field(description="YYYY-MM-DD (포함)")


class AnalysisPlan(BaseModel):
    """분석 요청의 계획."""
    skill: SkillName = Field(description="질문에 맞는 분석 skill 하나")
    question: str = Field(description="무엇을 밝힐 것인가 (한 문장)")
    target: list[str] = Field(default_factory=list, description="분석 대상: 제품·공정·설비·챔버·센서·이벤트 (지시문에 나온 그대로)")
    period: PlanPeriod | None = Field(default=None, description="지시문의 기간. 없으면 null")
    data_needs: list[str] = Field(default_factory=list, description="DB에 요청할 데이터 (자연어, 구체적으로, 최대 3개)")
    assumptions: list[str] = Field(default_factory=list, description="적용한 기본값 (예: 기간 미지정 → 최근 14일)")
    missing: list[str] = Field(default_factory=list, description="추측 없이는 분석할 수 없어 빠진 항목 전부. 없으면 빈 목록")


PLANNER_PROMPT = """\
너는 반도체 Fab 수율·불량 분석 요청의 계획을 세운다. 데이터를 조회하거나 분석하지 않는다. 계획만 스키마로 출력한다.

skill 목록:
{catalog}

규칙:
- 지시문만 보고 판단한다(대화 맥락은 없다).
- 대상이 적혀 있지 않으면 **Fab 전체**가 대상이다. 원인 분석·비교·Pareto·상관 분석은 대상을 찾는 것이 목적이므로
  "기간 수율 하락 원인 분석"처럼 지표와 기간만 있어도 충분하다 → missing이 아니다. target은 빈 목록으로 둔다.
- missing에 넣는 경우 (이것들뿐이다):
  * 대상이 지칭어("그 챔버", "아까 그 설비", "이전 Lot")로만 주어져서, 지칭하는 실체를 알 수 없음
  * 무엇을 분석할지(지표·질문) 자체가 없음 (예: "분석해줘", "봐줘")
  * 특정 이벤트의 영향을 묻는데 어떤 이벤트인지(설비·시각·종류) 전혀 알 수 없음
- 기간이 없으면 missing이 아니다. 최근 {default_days}일({default_from} ~ {default_to})을 period에 넣고 assumptions에 적는다.
- data_needs는 skill 절차에 맞게, 정상 비교 구간·대조군이 필요하면 포함해서 최대 3개로 묶는다.
- missing 항목 이름은 짧게: 대상 / 분석 내용 / 기간 / 이벤트 / 설비 / 챔버 / 센서 중에서.
오늘은 {today}이다.
"""


def build_prompt(today: str, default_days: int, catalog: dict[str, str]) -> str:
    from datetime import timedelta

    t = date.fromisoformat(today)
    return PLANNER_PROMPT.format(
        catalog="\n".join(f"- {k}: {v}" for k, v in catalog.items()), today=today, default_days=default_days,
        default_from=(t - timedelta(days=default_days)).isoformat(), default_to=(t - timedelta(days=1)).isoformat(),
    )


def plan(task: str, today: str, default_days: int, catalog: dict[str, str], model=None) -> tuple[AnalysisPlan, dict]:
    """반환: (계획, usage)."""
    from contracts.llm_cache import system_message

    real = model is None
    if model is None:
        from langchain_anthropic import ChatAnthropic

        model = ChatAnthropic(model=get_settings().model("analysis"), max_tokens=4000, timeout=60, max_retries=1)
    llm = model.with_structured_output(AnalysisPlan, method="json_schema", include_raw=True)
    out = llm.invoke([system_message(build_prompt(today, default_days, catalog), real_model=real),
                      {"role": "user", "content": task}])
    if out.get("parsing_error") or out.get("parsed") is None:
        raise ValueError(f"계획 파싱 실패: {out.get('parsing_error')}")
    return out["parsed"], (getattr(out.get("raw"), "usage_metadata", None) or {})


def missing_message(p: AnalysisPlan) -> str:
    items = ", ".join(dict.fromkeys(p.missing))
    hints = {
        "대상": "분석할 대상(제품, 공정, 설비·챔버 등)",
        "분석 내용": "무엇을 알고 싶은지(예: 수율 하락 원인, 결함 유형 비중, 특정 알람의 영향)",
        "이벤트": "영향을 볼 이벤트(설비, 시각, 알람·PM 종류)",
    }
    detail = [hints[m] for m in p.missing if m in hints]
    msg = f"분석에 필요한 정보가 부족합니다: {items}."
    if detail:
        msg += " 필요한 것: " + " / ".join(detail) + "."
    return msg


def to_instruction(task: str, p: AnalysisPlan) -> str:
    """계획의 data_needs는 지시문에 넣지 않는다: 계획 단계는 skill 본문을 읽지 않아서 데이터 목록이 skill과 어긋나고,
    에이전트가 그 목록을 따르다 계산 예산을 다 써 버렸다(2026-11-25 재평가 P1). 데이터는 skill의 'DB에 요청할 데이터'를 따른다."""
    period = f"{p.period.start} ~ {p.period.end} (끝 날짜 포함)" if p.period else "지시문 참고"
    lines = [task, "", "[분석 계획 — 계획 단계 결과. 이 skill을 read_skill로 읽고, 데이터 요청은 skill의 목록을 따를 것]",
             f"- skill: {p.skill}", f"- 질문: {p.question}", f"- 대상: {', '.join(p.target) or 'Fab 전체'}",
             f"- 기간: {period}"]
    if p.assumptions:
        lines.append("- 가정('가정과 한계'에 적을 것): " + "; ".join(p.assumptions))
    return "\n".join(lines)
