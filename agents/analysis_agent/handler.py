"""분석 agent POST /v1/invoke 핸들러.

요청 → ① 분석 계획(LLM 1회) → 코드 판정 ─┬ missing → missing_info (DB·에이전트 호출 없음)
                                          └ proceed → ② 분석 에이전트(계획 붙인 지시문)
      → ③ 결과 검사(코드): 4개 구획 + 근거 없는 숫자 → 문제가 있으면 1회 수정 요청 → 그래도 남으면 응답에 표시
계획 LLM 호출이 실패하면 계획 없이 진행한다(fail-open).
"""
import re

from langchain_core.messages import HumanMessage
from langgraph.errors import GraphRecursionError

from agents.analysis_agent import ids
from agents.analysis_agent import planner as pl
from agents.analysis_agent import state as st
from agents.analysis_agent.agent import get_agent, today
from agents.analysis_agent.settings import get_analysis_settings
from agents.analysis_agent.tools import skill_catalog
from agents.analysis_agent.notes import build_notes
from contracts import llm_cache, progress, store
from contracts.config import TIMEOUTS
from contracts.context import remaining_time
from contracts.log_utils import log_event
from contracts.schemas import AgentRequest, AgentResponse

_DECIMAL = re.compile(r"(?<![\w.])\d+\.\d+(?!\d|\.\d)")
# 비교 기준값(p < 0.001, |ρ|<0.05, ≥ 0.5)은 데이터 주장이 아니라 판정 문턱이다 → 대조 대상에서 뺀다
_CUTOFF = re.compile(r"[<>≤≥]=?\s*-?(\d+\.\d+)")
SECTIONS = ("결론", "핵심 수치", "근거", "가정과 한계")
REPAIR_MIN_REMAINING = 50  # 수정 요청은 호출자 마감(기본 분석 한도 360초)까지 이만큼 남았을 때만


def final_text(messages: list) -> str:
    for m in reversed(messages):
        if getattr(m, "type", "") != "ai":
            continue
        c = m.content
        if isinstance(c, str):
            if c.strip():
                return c.strip()
            continue
        text = "\n".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text").strip()
        if text:
            return text
    return ""


def _derived(n: str, line: str, ev: set[float]) -> bool:
    """n이 **같은 줄에 나란히 쓴 두 값**의 차이·비율로 정확히 설명되나 (Q1 B36: '89.98% → 88.45% (−1.53%p)').
    두 값은 근거(계산 출력·DB 결과)에 있는 숫자여야 한다. 증거 숫자 아무 둘이 아니라 답에 함께 쓴 값만 —
    그래야 지어낸 숫자를 걸러내는 힘이 남는다. 계산이 틀리면 여전히 걸린다."""
    d = len(n.split(".")[1])
    target = abs(float(n))
    vals = [float(x) for x in _DECIMAL.findall(line) if x != n and float(x) in ev]
    for i, a in enumerate(vals):
        for b in vals[i + 1:]:
            cands = [abs(a - b)]
            if b:
                cands += [a / b * 100, a / b, abs(a / b * 100 - 100)]
            if a:
                cands += [b / a * 100, b / a, abs(b / a * 100 - 100)]
            if any(round(c, d) == target for c in cands):
                return True
    return False


def number_mismatch(text: str, evidence: str) -> list[str]:
    """최종 답의 소수가 툴 결과(DB·계산 출력)에 값으로 있는지. 없으면 근거 없는 숫자.
    같은 줄의 두 근거 숫자로 계산되는 차이·비율은 인정한다 (Q1 B36)."""
    ev = {float(n) for n in _DECIMAL.findall(evidence)}
    cutoffs = set(_CUTOFF.findall(text))
    out = set()
    for line in text.splitlines():
        for n in _DECIMAL.findall(line):
            if float(n) in ev or n in cutoffs or _derived(n, line, ev):
                continue
            out.add(n)
    return sorted(out)


def missing_defect(text: str, skills_read: list[str]) -> bool:
    """원인 분석인데 결함 유형(시그니처) 근거가 답에 없나 (Q1 B33). 결함 데이터가 없다고 밝혔으면 통과."""
    if "root_cause_commonality" not in skills_read:
        return False
    if re.search(r"결함\s*(데이터|정보|검사\s*결과)[^.\n]{0,12}(없|부족|확인되지)", text):
        return False
    return not any(w.lower() in text.lower() for w in _defect_words())


def _defect_classes() -> dict[str, list[str]]:
    import yaml

    from contracts.config import get_settings
    onto = yaml.safe_load((get_settings().mock_data_dir / "ontology" / "fab_ontology.yaml").read_text(encoding="utf-8"))
    return {code: [code, *((v or {}).get("aliases") or [])] for code, v in (onto.get("defect_classes") or {}).items()}


def _defect_words() -> list[str]:
    return [w for ws in _defect_classes().values() for w in ws]


def _said(text_key: str, names: list[str]) -> bool:
    return any(n and ids._key(n) in text_key for n in names)


def _said_date(text: str, day: str) -> bool:
    """'2026-11-18'을 '2026-11-18'·'11-18'·'11/18'·'11.18'·'11월 18일' 중 하나로 썼나."""
    m = re.match(r"\d{4}-(\d{2})-(\d{2})$", day or "")
    if not m:
        return True
    mo, d = int(m[1]), int(m[2])
    return bool(re.search(rf"(?<!\d)0?{mo}\s*[-/.]\s*0?{d}(?!\d)|{mo}\s*월\s*{d}\s*일", text))


def record_gaps(text: str, s: st.AnalysisState) -> list[str]:
    """최종 답이 저장한 결론 기록(v1.3)을 담았나 — 빠진 항목 이름. 원인 분석이 아니면 검사하지 않는다 (docs/conclusion_schema_plan.md).
    기록이 없으면 'save_analysis'. 결함 유형은 기록에 있으면 그 유형, 없으면 예전 B33 검사."""
    if "root_cause_commonality" not in s.skills_read:
        return []
    if not s.analysis_ids:
        return ["save_analysis"]
    try:
        rec = store.load_analysis(s.analysis_ids[-1])
    except store.StoreError:
        return []
    gaps, key = [], ids._key(text)
    rc = rec.root_cause
    if rc:
        if not _said(key, [rc.eqp_id]):
            gaps.append(f"원인 설비 {rc.eqp_id}")
        if not _said(key, ids.names_for("chamber", rc.chamber) or [rc.chamber]):
            gaps.append(f"원인 챔버 {rc.chamber}")
        if rc.sensor and not _said(key, ids.names_for("sensor", rc.sensor) or [rc.sensor]):
            gaps.append(f"원인 센서 {rc.sensor}")
    if rec.onset and rec.verdict == "cause_found" and not _said_date(text, rec.onset):
        gaps.append(f"이상 시작일 {rec.onset}")
    if rec.defect_signature:
        cls = rec.defect_signature.class_
        if not _said(key, _defect_classes().get(cls, [cls])):
            gaps.append(f"결함 유형 {cls}")
    elif missing_defect(text, s.skills_read):
        gaps.append("결함 유형")
    return gaps


def strip_preamble(text: str) -> str:
    """수정 요청 뒤 모델이 붙이는 머리말('확인되었습니다. 다시 씁니다')을 첫 '결론' 줄 앞에서 잘라낸다."""
    m = re.search(r"^.*결론", text, re.M)
    return text[m.start():].lstrip() if m and m.start() > 0 else text


def missing_sections(text: str) -> list[str]:
    return [x for x in SECTIONS if x not in text]


def _usage(messages: list) -> tuple[int, int, int]:
    calls = inp = out = 0
    for m in messages:
        if getattr(m, "type", "") == "ai":
            calls += 1
            u = getattr(m, "usage_metadata", None) or {}
            inp += u.get("input_tokens", 0)
            out += u.get("output_tokens", 0)
    return calls, inp, out


def repair_request(mism: list[str], secs: list[str], defect: bool = False, gaps: list[str] | None = None) -> str:
    parts = []
    gaps = list(gaps or [])
    if "save_analysis" in gaps:
        gaps.remove("save_analysis")
        parts.append("save_analysis를 하지 않았다. 결론을 save_analysis로 먼저 저장한 뒤 최종 답을 써라.")
    if "결함 유형" in gaps:
        gaps.remove("결함 유형")
        defect = True
    if gaps:
        parts.append(f"저장한 분석 기록의 {', '.join(gaps)}가 최종 답에 없다. 결론·근거에 그대로 적어라.")
    if mism:
        parts.append(f"최종 답의 숫자 {', '.join(mism)}는 run_python 출력이나 DB 결과에 없다. 출력에 있는 값을 그대로 쓰거나, "
                     "필요한 계산(차이·비율·증감률 포함)을 run_python으로 해서 print한 뒤 그 값을 써라.")
    if secs:
        parts.append(f"최종 답에 다음 제목이 없다: {', '.join(secs)}. 결론 / 핵심 수치 / 근거 / 가정과 한계 형식을 지켜라.")
    if defect:
        parts.append("근거에 결함 유형(시그니처, 예: PARTICLE·SCRATCH)이 없다. 조회한 결함 데이터의 유형을 근거에 적거나, "
                     "결함 데이터가 없었다면 그렇게 밝혀라.")
    return ("[검증] " + " ".join(parts) + " 고친 최종 답 전체를 '결론:'부터 다시 써라(앞에 다른 말을 붙이지 말 것). "
            + ("" if any("save_analysis를 하지" in p for p in parts) else "save_analysis는 다시 하지 않아도 된다."))


def build_response(s: st.AnalysisState, text: str, unresolved: list[str] | None = None) -> AgentResponse:
    # 응답 종류는 LLM의 문장이 아니라 실패 기록으로 정한다 (B47): DB 호출이 시스템 오류로 끝났고 받은 데이터가 하나도 없는데
    # 답을 못 냈으면(정보 부족·시스템 오류·빈 답) 그것은 되묻기가 아니라 시스템 오류다. 원인(caused_by)은 서버 틀이 붙인다.
    got_data = any(d.source == "db" for d in s.data.values())
    gave_up = not text or "[정보 부족]" in text or "[시스템 오류]" in text
    if s.db_system_errors and gave_up and (not got_data or "[시스템 오류]" in text):
        return AgentResponse.fail("데이터를 조회하지 못해 분석을 끝내지 못했습니다.", kind="system", code=s.db_system_errors[-1])
    if "[정보 부족]" in text:
        body = text[text.index("[정보 부족]"):].replace("[정보 부족]", "", 1).strip()
        return AgentResponse.fail(body or s.db_missing_info or "분석에 필요한 정보가 부족합니다.", kind="missing_info")
    if not text:
        return AgentResponse.fail("분석을 끝내지 못했습니다(시간·반복 상한). 범위를 좁혀 다시 요청하세요.")
    if unresolved:
        text += f"\n\n(검증 메모: 다음 숫자는 계산 출력에서 확인되지 않았습니다: {', '.join(unresolved)})"
    # 위치 정보(uri·형식·행 수)를 채운 산출물 — R4
    arts = [store.make_artifact("analysis", a, "분석 결과(원인·판정·임계치)") for a in s.analysis_ids]
    arts += [store.make_artifact("chart", cid, title or "차트") for cid, title in s.charts]
    used = [d for d in s.data.values() if d.source == "db"][:3]
    arts += [store.make_artifact("result", d.data_id, f"분석에 쓴 데이터 {d.rows}행", rows=d.rows) for d in used]
    return AgentResponse.ok(text, artifacts=arts)


def handle(req: AgentRequest, agent=None, planner_model=None) -> AgentResponse:
    """agent / planner_model 인자는 테스트용 주입."""
    cfg = get_analysis_settings()
    with st.analysis_state(req.trace_id) as s:
        messages: list = []
        text, run_status, plan_usage = "", "ok", {}
        plan_obj: pl.AnalysisPlan | None = None
        instruction = req.task

        # ① 분석 계획
        if cfg.feature_planner:
            try:
                progress.emit("info", "plan", "분석 요청 해석 중")
                plan_obj, plan_usage = pl.plan(req.task, today(), cfg.default_period_days, skill_catalog(), model=planner_model)
                log_event("analysis", "plan", trace_id=req.trace_id, plan=plan_obj.model_dump())
                if plan_obj.missing:
                    resp = AgentResponse.fail(pl.missing_message(plan_obj), kind="missing_info", missing=plan_obj.missing)
                    _log_summary(req, s, resp, [], plan_obj, plan_usage, "planner_missing", [], False)
                    return resp
                instruction = pl.to_instruction(req.task, plan_obj)
            except Exception as e:  # noqa: BLE001 - 계획 실패는 계획 없이 진행
                log_event("analysis", "planner_error", trace_id=req.trace_id, error=f"{type(e).__name__}: {e}")

        # ② 분석 에이전트
        agent = agent or get_agent()
        config = {"recursion_limit": cfg.recursion_limit}
        try:
            out = agent.invoke({"messages": [{"role": "user", "content": instruction}]}, config=config)
            messages = out["messages"]
            text = final_text(messages)
        except GraphRecursionError:
            run_status = "recursion_limit"

        # ③ 결과 검사 + 1회 수정
        repaired = False
        mism: list[str] = []
        repair_skipped = ""
        if text and "[정보 부족]" not in text:
            mism = number_mismatch(text, s.evidence())
            secs = missing_sections(text)
            gaps = record_gaps(text, s)  # 결론 기록 대조 (v1.3) — 결함 유형 검사(B33)를 포함
            defect = bool(gaps)
            # 남은 시간: 호출자가 준 실제 마감(M-7)으로. 없으면 예전처럼 300초 기준 — 고정 300초 때문에 280초짜리 원인 분석은
            # 보완 요청을 한 번도 못 했다 (Q1 B36: P1 repaired=False)
            rem = remaining_time()
            remaining = rem if rem is not None else TIMEOUTS["analysis"] - s.elapsed()
            if (mism or secs or defect) and remaining <= REPAIR_MIN_REMAINING:
                repair_skipped = "time"
            elif mism or secs or defect:
                progress.emit("info", "repair", "결과 검토 후 보완 중")
                try:
                    out = agent.invoke({"messages": messages + [HumanMessage(repair_request(mism, secs, gaps=gaps))]}, config=config)
                    new_text = strip_preamble(final_text(out["messages"][len(messages):]))
                    if new_text:
                        messages, text, repaired = out["messages"], new_text, True
                        mism = number_mismatch(text, s.evidence())
                except GraphRecursionError:
                    pass
        s.unverified = list(mism)
        if repair_skipped:
            log_event("analysis", "repair_skipped", trace_id=req.trace_id, reason=repair_skipped, remaining_s=round(remaining, 1))
        resp = build_response(s, text, unresolved=mism)
        if resp.status == "ok":  # 판단 근거: 계획·skill·문서·DB 조건 기록에서 (U0)
            resp.trace_notes = build_notes(s, plan_obj)
            if s.db_system_errors:  # 답은 냈지만 일부 조회가 실패했다 → '확인할 점'에 나오게 (B47)
                from contracts.errors import describe
                from contracts.schemas import TraceNote
                resp.trace_notes.append(TraceNote(kind="검증", text=f"일부 데이터를 조회하지 못했습니다 ({describe(s.db_system_errors[-1], 'db')[0]})"))
        _log_summary(req, s, resp, messages, plan_obj, plan_usage, run_status, mism, repaired)
        return resp


def _log_summary(req, s, resp, messages, plan_obj, plan_usage, run_status, mism, repaired) -> None:
    calls, inp, outp = _usage(messages)
    cache, plan_cache = llm_cache.cache_tokens_of(messages), llm_cache.cache_tokens(plan_usage)
    if plan_usage:
        calls += 1
        inp += plan_usage.get("input_tokens", 0)
        outp += plan_usage.get("output_tokens", 0)
    verdict = None
    if s.analysis_ids:
        try:
            verdict = store.load_analysis(s.analysis_ids[-1]).verdict
        except store.StoreError:
            pass
    text = resp.result if resp.status == "ok" else ""
    log_event(
        "analysis", "summary", trace_id=req.trace_id, status=resp.status, error_kind=resp.error_kind, run=run_status,
        planned_skill=plan_obj.skill if plan_obj else None,
        skill=s.skills_read[0] if s.skills_read else (plan_obj.skill if plan_obj else None), skills=s.skills_read,
        db_calls=s.db_calls, python_runs=s.python_runs, docs=s.docs_searched, analysis_ids=s.analysis_ids,
        verdict=verdict, repaired=repaired, number_mismatch=len(mism), mismatched=mism[:10],
        sections_missing=missing_sections(text) if text else [],
        llm_calls=calls, input_tokens=inp, output_tokens=outp, elapsed_s=round(s.elapsed(), 1),
        cache_read_tokens=cache[0] + plan_cache[0], cache_write_tokens=cache[1] + plan_cache[1],  # 프롬프트 캐싱 효과
    )
