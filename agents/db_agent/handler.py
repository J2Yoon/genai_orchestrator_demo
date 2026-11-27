"""POST /v1/invoke 핸들러 (plan.md 2장).

요청 → ① 구조화(LLM 1회) → 코드 판정 ─┬ not_allowed / missing_info → 바로 반환 (에이전트 호출 안 함)
                                       └ proceed → ② SQL 에이전트(해석 붙인 지시문) → ③ 결과 정리
구조화 LLM 호출이 실패하면 구조화 없이 에이전트로 진행한다 (fail-open, 로그 남김).
"""
from langgraph.errors import GraphRecursionError

from agents.db_agent import state as st
from agents.db_agent import structurer as sx
from agents.db_agent.agent import get_agent, today
from agents.db_agent.knowledge import get_knowledge
from agents.db_agent.notes import build_notes
from agents.db_agent.responder import build_response, final_text
from agents.db_agent.settings import get_db_settings
from contracts import progress
from contracts.log_utils import log_event
from contracts.schemas import AgentRequest, AgentResponse


def _usage(messages: list) -> tuple[int, int, int]:
    calls = inp = out = 0
    for m in messages:
        if getattr(m, "type", "") == "ai":
            calls += 1
            u = getattr(m, "usage_metadata", None) or {}
            inp += u.get("input_tokens", 0)
            out += u.get("output_tokens", 0)
    return calls, inp, out


def handle(req: AgentRequest, agent=None, structurer_model=None) -> AgentResponse:
    """agent / structurer_model 인자는 테스트용 주입."""
    cfg = get_db_settings()
    with st.request_state(req.trace_id) as s:
        messages: list = []
        text = ""
        sr: sx.StructuredRequest | None = None
        s_usage: dict = {}
        verdict = sx.Verdict("proceed")
        instruction = req.task

        if cfg.feature_structurer:
            try:
                progress.emit("info", "structure", "질문 해석 중")
                sr, s_usage = sx.structure(req.task, today(), cfg.default_period_days, model=structurer_model)
                verdict = sx.validate(sr, today(), cfg.default_period_days)
                instruction = sx.to_instruction(req.task, sr)
                log_event("db", "structured", trace_id=req.trace_id, structured=sr.model_dump(), verdict=verdict.action)
            except Exception as e:  # noqa: BLE001 - 구조화 실패는 에이전트로 진행
                log_event("db", "structurer_error", trace_id=req.trace_id, error=f"{type(e).__name__}: {e}")
                sr = None

        if verdict.action == "not_allowed":
            resp = AgentResponse.fail(verdict.message, kind="not_allowed")
        elif verdict.action == "missing_info":
            resp = AgentResponse.fail(verdict.message, kind="missing_info", missing=verdict.missing)
        else:
            try:
                out = (agent or get_agent()).invoke(
                    {"messages": [{"role": "user", "content": instruction}]},
                    config={"recursion_limit": cfg.recursion_limit},
                )
                messages = out["messages"]
                text = final_text(messages)
            except GraphRecursionError:
                s.stopped = s.stopped or "에이전트 반복 상한에 도달했습니다."
            resp = build_response(s, text, sr)
            if resp.status == "ok" and s.last_ok_sql:  # 판단 근거: 실제로 실행한 SQL + 구조화 결과에서 (U0)
                try:
                    resp.trace_notes = build_notes(get_knowledge(), s.last_ok_sql,
                                                   len(s.last_ok_df) if s.last_ok_df is not None else 0, sr,
                                                   params=s.last_ok_params)
                except Exception as e:  # noqa: BLE001 - 근거를 못 만들어도 답은 나간다
                    log_event("db", "notes_error", trace_id=req.trace_id, error=f"{type(e).__name__}: {e}")

        calls, inp, outp = _usage(messages)
        from contracts import llm_cache
        cache, s_cache = llm_cache.cache_tokens_of(messages), llm_cache.cache_tokens(s_usage)
        if s_usage:
            calls += 1
            inp += s_usage.get("input_tokens", 0)
            outp += s_usage.get("output_tokens", 0)
        log_event(
            "db", "summary", trace_id=req.trace_id, today=today(), status=resp.status, error_kind=resp.error_kind,
            verdict=verdict.action, attempts=s.sql_failures, sql_runs=len([a for a in s.attempts if a.sql]),
            probes=s.probe_count, llm_calls=calls, input_tokens=inp, output_tokens=outp,
            cache_read_tokens=cache[0] + s_cache[0], cache_write_tokens=cache[1] + s_cache[1],  # 프롬프트 캐싱 효과
            elapsed_s=round(s.elapsed(), 2), final_sql=s.last_ok_sql, final_text=text[:500],
        )
        return resp
