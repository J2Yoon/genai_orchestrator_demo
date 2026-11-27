"""분석 agent의 판단 근거 (U0) — 실제 실행 기록에서 코드가 만든다. LLM 없음.

- 해석: 분석 계획(planner)의 질문·대상·기간 (계획 단계가 실제로 정한 것)
- 방법: 실제로 읽은 skill과 그 skill의 판정 기준 (skill 문서의 고정 문장)
- 출처: 검색에서 실제로 나온 사내 문서
- 가정: 계획이 적용한 기본값
- 데이터·조건: DB agent가 돌려준 근거를 그대로 이어받는다 (실행한 SQL 기준)
"""
from contracts.progress import SKILL_NAME
from contracts.schemas import TraceNote

# skill별 판정 기준 한 줄 — skill 문서의 '판정' 절 요약 (지어낸 설명이 아니라 그 skill을 읽었을 때만 붙는다)
SKILL_RULE = {
    "root_cause_commonality": "저수율 웨이퍼(제품 기준선 −5%p 이하)가 특정 설비·챔버에 몰렸는지 비교하고 카이제곱 검정(p < 0.01), "
                              "시작 시점·센서·결함 유형으로 확인",
    "yield_trend": "그룹별 수율(die 합계)과 일별 추이를 비교, 제품 기준선 ±3%p 안이면 이상 없음",
    "sensor_threshold": "정상 구간의 센서 분포로 WARN/HOLD 기준값을 정하고 연속 판정(최근 N장 중 M장)으로 오경보를 줄임",
    "event_impact": "이벤트 전후 수율을 대상·대조군으로 비교(이중 차분)하고 시점이 맞는지 확인",
    "defect_pattern": "결함 위치(반경)·유형 분포를 기간·설비별로 비교",
    "sensor_correlation": "웨이퍼별 센서 값과 수율의 상관을 보고, 구간별 수율 차이로 확인",
}
UNVERIFIED_PREFIX = "계산 출력에서 확인되지 않은 숫자:"
YIELD_SKILLS = {"root_cause_commonality", "yield_trend", "event_impact"}


def build_notes(state, plan=None) -> list[TraceNote]:
    notes: list[TraceNote] = []
    if plan is not None:
        if getattr(plan, "question", ""):
            notes.append(TraceNote(kind="해석", text=f"분석 질문: {plan.question}"))
        scope = []
        if getattr(plan, "target", None):
            scope.append("대상 " + ", ".join(plan.target[:5]))
        if getattr(plan, "period", None):
            scope.append(f"기간 {plan.period.start} ~ {plan.period.end}")
        if scope:
            notes.append(TraceNote(kind="조건", text="분석 범위: " + " / ".join(scope)))
    for name in state.skills_read[:2]:
        rule = SKILL_RULE.get(name)
        label = SKILL_NAME.get(name, name)
        notes.append(TraceNote(kind="방법", text=f"방법: {label}" + (f" — {rule}" if rule else "")))
    if any(n in YIELD_SKILLS for n in state.skills_read):
        notes.append(TraceNote(kind="방법", text="수율 계산: die 합계 기준 SUM(good_die)/SUM(total_die) (SOP)"))
    if state.docs_found:
        notes.append(TraceNote(kind="출처", text="참고 문서: " + "; ".join(state.docs_found[:3])))
    for a in (getattr(plan, "assumptions", None) or [])[:2]:
        notes.append(TraceNote(kind="가정", text=a))
    if getattr(state, "id_fixes", None):  # 저장 때 이름을 ID로 바꿈 (Q1 B37·B39)
        notes.append(TraceNote(kind="검증", text="ID로 정규화: " + ", ".join(state.id_fixes[:4])))
    if getattr(state, "unverified", None):  # 보완 후에도 계산 출력에 없는 숫자 (Q1 B36) — Main 답 머리 ⚠로 올라간다
        notes.append(TraceNote(kind="검증", text=f"{UNVERIFIED_PREFIX} {', '.join(state.unverified[:6])}"))
    for n in notes:
        n.agent = "analysis"
    notes.extend(state.db_notes)  # DB agent 기록은 agent="db" 그대로
    return notes
