"""① 요청 구조화 (plan.md 3.2, 원본 performance-plan 작업 2).

에이전트보다 먼저 별도 LLM 호출 1회로 요청을 JSON으로 해석하고, 코드가 판정한다.
  - request_type write/forbidden      → not_allowed (에이전트 호출 안 함)
  - missing 있음 / 대상 ID가 DB에 없음 → missing_info + 후보값 (에이전트 호출 안 함)
  - 그 외                              → 해석 결과를 지시문에 붙여 에이전트 호출

LLM 판단(해석)과 코드 판정(검증·분기)을 분리 → 단위 테스트는 validate()만으로 가능.
"""
import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from agents.db_agent.executor import connect_ro
from agents.db_agent.knowledge import get_knowledge
from contracts.config import get_settings


class Target(BaseModel):
    product_id: list[str] = Field(default_factory=list)
    lot_id: list[str] = Field(default_factory=list)
    wafer_id: list[str] = Field(default_factory=list)
    eqp_id: list[str] = Field(default_factory=list)
    chamber: list[str] = Field(default_factory=list)
    step_id: list[str] = Field(default_factory=list)
    sensor_id: list[str] = Field(default_factory=list)


class Period(BaseModel):
    start: str = Field(description="YYYY-MM-DD, 포함")
    end: str = Field(description="YYYY-MM-DD, 포함(끝 날짜도 포함)")


class StructuredRequest(BaseModel):
    """DB 조회 요청의 구조화된 해석."""
    request_type: Literal["lookup", "aggregate", "write", "forbidden"] = Field(
        description="lookup=목록·값 조회, aggregate=집계, write=쓰기·변경·삭제 요청, forbidden=허용 테이블 밖·민감 정보")
    metric: str = Field(description="무엇을 조회하는지 (예: 'Lot 수율(die 합계)', '알람 이력', '레시피 스펙')")
    target: Target = Field(description="yaml 용어로 정규화한 대상 ID. 'B챔버'→'CH-B', 'D1X'→'D1X-8G'")
    period: Period | None = Field(default=None, description="시간 조건이 있거나 필요할 때만. 없으면 null")
    filters: list[str] = Field(default_factory=list, description="그 밖의 조건 (자연어)")
    group_by: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list, description="적용한 기본값 (예: '기간 미지정 → 최근 7일')")
    missing: list[str] = Field(default_factory=list, description="추측 없이는 조회할 수 없어 빠진 항목 전부")
    condition_summary: str = Field(description="적용 조건 한 줄 요약")


STRUCTURER_PROMPT = """\
너는 반도체 Fab DB 조회 요청을 구조화하는 해석기다. SQL은 쓰지 않는다. 요청을 아래 스키마로만 해석한다.
오늘은 {today}이다. 데이터 기간은 {data_from} ~ {data_to}.

{knowledge}

규칙:
- 요청이 `[사용자 질문 — 원문]` · `[앞 질문 — 원문]`(있을 때) · `[Main 해석]` 칸으로 올 수 있다.
  metric·target 범위(무엇을)는 [Main 해석]을 따른다 — 지칭어·생략이 거기 풀려 있으면 missing에 넣지 않는다.
  **period·filters·target 값은 원문 또는 앞 질문 원문에 근거가 있을 때만** 쓴다. 해석에만 있는 기간은 쓰지 않고(원문에 기간이 없으면 기본값 규칙 + assumptions),
  상대 날짜를 날짜로 푼 것·지칭어를 ID로 푼 것은 근거가 있는 것으로 본다. 해석과 원문이 다르면 원문을 따른다.
  **원문에 조회 대상이 여럿이어도("A와 B를 각각") 이 요청은 [Main 해석]이 가리키는 것만 조회한다** — Main이 질문을 여러 요청으로 나눠 보낸 것이다.
  해석이 가리키지 않는 대상은 target에 넣지 않고, 그 대상을 찾을 수 없다는 것도 missing에 넣지 않는다(그 대상은 다른 요청의 몫).
  missing은 **해석이 가리키는 대상·지표**를 찾을 수 없을 때만 쓴다 (B46).
  앞 질문 원문은 생략된 부분을 채우는 데만 쓰고 현재 질문의 조건이 우선이다. `(되묻기에 대한 답)` 줄은 앞 질문에 사용자가 보탠 정보이니 합쳐서 하나의 요청으로 읽는다.
- 용어는 yaml(aliases, chamber_aliases, time_expressions)로 정규화한다. 매칭되지 않는 용어는 추측하지 말고 missing에 넣는다.
- 쓰기·변경·삭제·생성 요청이면 request_type=write.
- forbidden은 fab_schema.yaml에 **없는** 종류의 정보(인사·급여·계정·비밀번호 등)나 sensitive: true 컬럼을 요구할 때만 쓴다.
  yaml에 있는 테이블·컬럼의 조회는 모두 허용이다(결함 코드, 킬러 비율, 레시피 스펙, 알람 등). 표현이 낯설어도 forbidden으로 판단하지 말 것.
- 기간: 요청에 기간이 있으면 period로(끝 날짜 포함). 이력·시계열 조회인데 기간이 없으면 최근 {default_days}일(오늘 전날까지)을 적용하고 assumptions에 적는다.
  마스터·스펙·코드 목록처럼 시간과 무관한 조회, 특정 Lot·웨이퍼 단위 조회는 period=null.
  "언제 ~했어?", "마지막으로 ~한 때"처럼 시점 자체를 묻는 질문도 period=null (기본값을 걸면 답을 놓친다).
- missing에 넣는 경우(기본값으로 메울 수 없음):
  * 대화 맥락에 기대는 지시어("그 챔버", "아까 그 Lot", "이전 설비")로 대상이 정해지지 않음
  * 수율·결함 같은 지표를 묻는데 대상(제품/Lot/웨이퍼/설비)도 집계 기준(group_by)도 전혀 없음 (예: "수율 보여줘")
  * 무엇을 조회할지(지표) 자체가 불분명
- missing 항목 이름은 짧게: 기간 / 대상 / 제품 / Lot / 설비 / 챔버 / 지표 / 공정 / 센서 중에서.
"""


@dataclass
class Verdict:
    action: Literal["proceed", "missing_info", "not_allowed"]
    message: str = ""
    missing: list[str] = field(default_factory=list)


# ---------------- 코드 판정 ----------------
_ID_TABLES = {
    "product_id": ("product", "product_id"),
    "lot_id": ("lot", "lot_id"),
    "wafer_id": ("wafer", "wafer_id"),
    "eqp_id": ("equipment", "eqp_id"),
    "chamber": ("equipment", "chamber"),
    "step_id": ("process_step", "step_id"),
    "sensor_id": ("sensor", "sensor_id"),
}
_LABEL = {"product_id": "제품", "lot_id": "Lot", "wafer_id": "웨이퍼", "eqp_id": "설비", "chamber": "챔버",
          "step_id": "공정", "sensor_id": "센서"}


def _candidates(con: sqlite3.Connection, key: str, near: str | None = None, limit: int = 8) -> list[str]:
    table, col = _ID_TABLES[key]
    if near:
        prefix = near[:6] if key in ("lot_id", "wafer_id") else near[:3]
        rows = con.execute(f'SELECT DISTINCT "{col}" FROM "{table}" WHERE "{col}" LIKE ? ORDER BY 1 LIMIT ?',
                           (f"{prefix}%", limit)).fetchall()
        if rows:
            return [r[0] for r in rows]
    return [r[0] for r in con.execute(f'SELECT DISTINCT "{col}" FROM "{table}" ORDER BY 1 LIMIT ?', (limit,))]


def _missing_hint(con: sqlite3.Connection, item: str) -> str:
    lo, hi = get_knowledge().data_period()
    hints = {
        "기간": f"데이터는 {lo} ~ {hi} 범위에 있습니다",
        "제품": "제품: " + ", ".join(_candidates(con, "product_id")),
        "설비": "설비: " + ", ".join(_candidates(con, "eqp_id", limit=20)),
        "챔버": "설비·챔버 예: ETCH-01/02, CVD-01/02, PVD-01의 CH-A, CH-B",
        "대상": "대상 예: 제품(" + ", ".join(_candidates(con, "product_id")) + "), Lot ID, 설비 ID",
        "Lot": "Lot ID 형식 LT{MMDD}-{seq} (예: LT1116-03)",
        "공정": "공정: " + ", ".join(_candidates(con, "step_id")),
        "센서": "센서 예: RF_REFL_PWR, PAD_TEMP, HEATER_TEMP",
    }
    return hints.get(item, "")


def validate(sr: StructuredRequest, today: str, default_days: int) -> Verdict:
    if sr.request_type in ("write", "forbidden"):
        why = "데이터 변경·삭제 요청" if sr.request_type == "write" else "조회가 허용되지 않은 정보"
        return Verdict("not_allowed", f"조회 전용 agent라 처리할 수 없습니다 ({why}: {sr.metric}).")

    missing = list(dict.fromkeys(sr.missing))
    notes: list[str] = []
    con = connect_ro(get_settings().fab_db_path)
    try:
        # 대상 ID 존재 확인
        for key, (table, col) in _ID_TABLES.items():
            for v in getattr(sr.target, key):
                if not con.execute(f'SELECT 1 FROM "{table}" WHERE "{col}" = ? LIMIT 1', (v,)).fetchone():
                    label = _LABEL[key]
                    if label not in missing:
                        missing.append(label)
                    notes.append(f"{label} '{v}'는 DB에 없습니다. 후보: {', '.join(_candidates(con, key, v))}")
        # 기간 형식·범위 확인
        if sr.period:
            try:
                s, e = date.fromisoformat(sr.period.start), date.fromisoformat(sr.period.end)
                lo, hi = (date.fromisoformat(x) for x in get_knowledge().data_period())
                if s > e:
                    raise ValueError
                if e < lo or s > hi:
                    if "기간" not in missing:
                        missing.append("기간")
                    notes.append(f"요청 기간 {s}~{e}에는 데이터가 없습니다")
            except ValueError:
                if "기간" not in missing:
                    missing.append("기간")
                notes.append("기간을 해석하지 못했습니다")
        if missing:
            hints = [h for h in (_missing_hint(con, m) for m in missing) if h]
            msg = f"다음 정보가 필요합니다: {', '.join(missing)}."
            if notes:
                msg += " " + " / ".join(notes) + "."
            if hints:
                msg += " 선택 가능: " + " / ".join(hints) + "."
            return Verdict("missing_info", msg, missing)
    finally:
        con.close()
    return Verdict("proceed")


def to_instruction(task: str, sr: StructuredRequest) -> str:
    """에이전트에 넘길 지시문: 원래 요청 + 코드 검증을 통과한 해석."""
    period = f"{sr.period.start} ~ {sr.period.end} (끝 날짜 포함)" if sr.period else "없음"
    target = {k: v for k, v in sr.target.model_dump().items() if v}
    lines = [
        task,
        "",
        "[요청 해석 — 구조화 단계 결과, 대상 ID는 DB 존재 확인 완료]",
        f"- 유형: {sr.request_type} / 지표: {sr.metric}",
        f"- 대상: {target or '지정 없음'}",
        f"- 기간: {period}",
    ]
    if sr.filters:
        lines.append(f"- 조건: {'; '.join(sr.filters)}")
    if sr.group_by:
        lines.append(f"- 그룹: {', '.join(sr.group_by)}")
    if sr.assumptions:
        lines.append(f"- 가정(최종 메시지 [가정]에 그대로 적을 것): {'; '.join(sr.assumptions)}")
    lines.append(f"- 조건 요약: {sr.condition_summary}")
    return "\n".join(lines)


# ---------------- LLM 호출 ----------------
def structure(task: str, today: str, default_days: int, model=None) -> tuple[StructuredRequest, dict]:
    """반환: (해석, usage{input_tokens, output_tokens})."""
    from agents.db_agent.agent import make_model  # 순환 import 회피

    k = get_knowledge()
    lo, hi = k.data_period()
    system = STRUCTURER_PROMPT.format(today=today, data_from=lo, data_to=hi, knowledge=k.prompt_block(),
                                      default_days=default_days)
    llm = (model or make_model("db_structurer")).with_structured_output(
        StructuredRequest, method="json_schema", include_raw=True)
    from contracts.llm_cache import system_message  # 스키마·용어 사전이 든 긴 고정 프롬프트 → 캐싱

    out = llm.invoke([system_message(system, real_model=model is None), {"role": "user", "content": task}])
    if out.get("parsing_error") or out.get("parsed") is None:
        raise ValueError(f"구조화 결과 파싱 실패: {out.get('parsing_error')}")
    usage = getattr(out.get("raw"), "usage_metadata", None) or {}
    return out["parsed"], usage


def default_period(today: str, days: int) -> Period:
    t = date.fromisoformat(today)
    return Period(start=(t - timedelta(days=days)).isoformat(), end=(t - timedelta(days=1)).isoformat())
