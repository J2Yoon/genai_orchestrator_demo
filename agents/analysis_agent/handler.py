"""분석 agent POST /v1/invoke 핸들러.

요청 → ① 분석 계획(LLM 1회) → 코드 판정 ─┬ missing → missing_info (DB·에이전트 호출 없음)
                                          └ proceed → ② 분석 에이전트(계획 붙인 지시문)
      → ③ 결과 검사(코드): 4개 구획 + 근거 없는 숫자 → 문제가 있으면 1회 수정 요청 → 그래도 남으면 응답에 표시
계획 LLM 호출이 실패하면 계획 없이 진행한다(fail-open).
"""
import re

from langchain_core.messages import HumanMessage
from langgraph.errors import GraphRecursionError

from agents.analysis_agent import planner as pl
from agents.analysis_agent import state as st
from agents.analysis_agent.agent import get_agent, today
from agents.analysis_agent.settings import get_analysis_settings
from agents.analysis_agent.tools import skill_catalog
from agents.analysis_agent.notes import build_notes
from contracts import progress, store
from contracts.log_utils import log_event
from contracts.schemas import AgentRequest, AgentResponse

_DECIMAL = re.compile(r"(?<![\w.])\d+\.\d+(?!\d|\.\d)")
# 비교 기준값(p < 0.001, |ρ|<0.05, ≥ 0.5)은 데이터 주장이 아니라 판정 문턱이다 → 대조 대상에서 뺀다
_CUTOFF = re.compile(r"[<>≤≥]=?\s*-?(\d+\.\d+)")
SECTIONS = ("결론", "핵심 수치", "근거", "가정과 한계")
REPAIR_MIN_REMAINING = 50  # 수정 요청은 호출자 타임아웃(300초)까지 이만큼 남았을 때만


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


def number_mismatch(text: str, evidence: str) -> list[str]:
    """최종 답의 소수가 툴 결과(DB·계산 출력)에 값으로 있는지. 없으면 근거 없는 숫자."""
    ev = {float(n) for n in _DECIMAL.findall(evidence)}
    cutoffs = set(_CUTOFF.findall(text))
    return sorted({n for n in _DECIMAL.findall(text) if float(n) not in ev and n not in cutoffs})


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


def repair_request(mism: list[str], secs: list[str]) -> str:
    parts = []
    if mism:
        parts.append(f"최종 답의 숫자 {', '.join(mism)}는 run_python 출력이나 DB 결과에 없다. 출력에 있는 값을 그대로 쓰거나, "
                     "필요한 계산을 run_python으로 해서 출력한 뒤 그 값을 써라.")
    if secs:
        parts.append(f"최종 답에 다음 제목이 없다: {', '.join(secs)}. 결론 / 핵심 수치 / 근거 / 가정과 한계 형식을 지켜라.")
    return ("[검증] " + " ".join(parts) + " 고친 최종 답 전체를 '결론:'부터 다시 써라(앞에 다른 말을 붙이지 말 것). "
            "save_analysis는 다시 하지 않아도 된다.")


def build_response(s: st.AnalysisState, text: str, unresolved: list[str] | None = None) -> AgentResponse:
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
        if text and "[정보 부족]" not in text:
            mism = number_mismatch(text, s.evidence())
            secs = missing_sections(text)
            remaining = 300 - s.elapsed()
            if (mism or secs) and remaining > REPAIR_MIN_REMAINING:
                progress.emit("info", "repair", "결과 검토 후 보완 중")
                try:
                    out = agent.invoke({"messages": messages + [HumanMessage(repair_request(mism, secs))]}, config=config)
                    new_text = strip_preamble(final_text(out["messages"][len(messages):]))
                    if new_text:
                        messages, text, repaired = out["messages"], new_text, True
                        mism = number_mismatch(text, s.evidence())
                except GraphRecursionError:
                    pass
        resp = build_response(s, text, unresolved=mism)
        if resp.status == "ok":  # 판단 근거: 계획·skill·문서·DB 조건 기록에서 (U0)
            resp.trace_notes = build_notes(s, plan_obj)
        _log_summary(req, s, resp, messages, plan_obj, plan_usage, run_status, mism, repaired)
        return resp


def _log_summary(req, s, resp, messages, plan_obj, plan_usage, run_status, mism, repaired) -> None:
    calls, inp, outp = _usage(messages)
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
    )
