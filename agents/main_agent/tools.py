"""Main agent 툴 3개 — 하위 agent 호출 래퍼 (plan.md 3.3).

각 툴이 코드로 하는 일:
  1. 상한 검사 (호출 수, 시간 예산)
  2. refs가 저장소에 실제로 있는 ID인지 확인 (만료·환각 ID 차단)
  3. contracts.client.call_agent (trace_id 그대로, depth+1)
  4. 호출 기록(Step) → /chat 응답의 steps
  5. 산출물을 세션에 등록
툴 설명(docstring)은 호출당하는 agent가 소유한다: agents/{agent}_agent/TOOL_DOC.md
"""
import time
from pathlib import Path

from langchain_core.tools import StructuredTool

from agents.main_agent import db_passthrough as dp
from agents.main_agent import state as st
from agents.main_agent.session import artifact_exists, get_session
from agents.main_agent.settings import get_main_settings
from contracts.client import call_agent, format_for_llm
from contracts.config import TIMEOUTS

_AGENTS_DIR = Path(__file__).resolve().parent.parent


def _tool_doc(agent: str, name: str = "TOOL_DOC.md") -> str:
    return (_AGENTS_DIR / f"{agent}_agent" / name).read_text(encoding="utf-8").strip()


def _blocked(agent: str, task: str, refs: list[str], message: str, code: str = "BLOCKED", order: tuple | None = None) -> str:
    s = st.current()
    if order is None:
        with s.lock:
            order = s.next_order()
    s.add_step(st.Step(agent, task, refs, "blocked", message, [], 0, error={"code": code}, order=order))
    return message


def _failed_analysis_this_turn(steps: list) -> bool:
    """이번 요청 안에서 분석이 실패했고, 그 뒤에 다시 성공하지 않았나 (T4: 뒤 단계 막기)."""
    failed = False
    for x in steps:
        if x.agent == "analysis":
            failed = x.status not in ("ok", "missing_info")
    return failed


def _call(agent: str, task: str, refs: list[str] | None = None) -> str:
    s = st.current()
    cfg = get_main_settings()
    refs = [r for r in (refs or []) if r]

    # 한 응답의 도구 호출 여러 개는 동시에 실행된다(docs/parallel_calls_plan.md) → 검사 + 호출 수 증가 + 순번을 잠금 안에서 한 번에
    with s.lock:
        order = s.next_order()
        # 하위 호출이 쓸 수 있는 시간 = 예산 − 지난 시간 − 최종 답 작성 몫 (B40: 호출 전에만 보면 하위 호출이 예산을 넘겨 웹 제한에 걸림)
        remaining = cfg.request_budget - s.elapsed() - cfg.answer_reserve
        block: tuple[str, str] | None = None
        if remaining < cfg.min_subcall:
            block = (f"[중단] 요청 시간 예산({cfg.request_budget}초)이 거의 다 되었다. 더 호출하지 말고 지금까지의 결과로 답하라.", "BUDGET")
        elif s.subcalls >= cfg.max_subcalls:
            block = (f"[중단] 이번 요청의 하위 agent 호출 상한({cfg.max_subcalls}회)에 도달했다. 더 호출하지 말고 지금까지의 결과로 답하라.",
                     "CALL_LIMIT")
        elif agent == "codegen" and s.running.get("analysis"):  # 분석과 같은 응답에서 함께 나옴 — 분석 ID가 아직 없다
            block = ("[차단] 분석이 아직 끝나지 않았다. 코드 생성은 분석 결과(analysis ID)를 받은 뒤 다음 응답에서 호출하라.", "BLOCKED")
        elif agent == "codegen" and _failed_analysis_this_turn(s.steps):  # 근거 분석이 실패했는데 코드를 만들지 않는다 (T4)
            block = ("[차단] 이번 요청에서 앞 단계(분석)가 실패해 코드를 만들지 않았다. 앞 분석 결과로 대신 만들지 말고, "
                     "지금까지의 결과와 실패 사유로 답하라.", "BLOCKED")
        else:
            missing = [r for r in refs if not artifact_exists(r)]
            if missing:
                block = (f"[차단] 저장소에 없는 산출물 ID: {', '.join(missing)}. ID를 지어내지 말 것. "
                         "이 대화에서 받은 ID만 쓰고, 분석 결과가 필요하면 먼저 call_analysis_agent를 호출하라.", "BLOCKED")
        if block is None:
            s.subcalls += 1
            s.running[agent] = s.running.get(agent, 0) + 1
    if block is not None:
        return _blocked(agent, task, refs, block[0], code=block[1], order=order)

    started = time.perf_counter()
    try:
        return _run(s, agent, task, refs, remaining, started, order)
    finally:
        with s.lock:
            s.running[agent] -= 1


def _run(s, agent: str, task: str, refs: list[str], remaining: float, started: float, order: tuple) -> str:
    resp = call_agent(agent, task, refs, timeout=min(float(TIMEOUTS[agent]), remaining))
    output = format_for_llm(resp, agent)  # 시스템 오류는 사용자용 문장으로 (오류 원문은 로그에만 — B48)
    artifacts = [a.model_dump() for a in resp.artifacts]
    if resp.result_id and not any(a["id"] == resp.result_id for a in artifacts):
        artifacts.append({"kind": "result", "id": resp.result_id, "summary": "조회 결과"})
    status = "ok" if resp.status == "ok" else (resp.error_kind or "system")
    notes = [{**n.model_dump(), "agent": n.agent or agent} for n in resp.trace_notes]
    error = None if resp.status == "ok" else {"code": resp.error_code, "http": resp.error_http, "caused_by": resp.caused_by}
    s.add_step(st.Step(agent, task, refs, status, output, artifacts, round((time.perf_counter() - started) * 1000), notes,
                       error=error, order=order))
    if s.session_id:
        get_session(s.session_id).register(artifacts)
    return output


def call_db_agent_impl(task: str) -> str:
    return _call("db", task)


def call_db_agent_passthrough_impl(task: str) -> str:
    """Main 해석(task) + 사용자 원문 + 앞 질문 원문을 함께 (T5 Part 2 C 방식). 원문은 코드가 붙인다."""
    s = st.current()
    session = get_session(s.session_id) if s.session_id else None
    turns = session.turns if session else []
    original = dp.original_question(s.message, turns)
    previous = dp.previous_question(turns)
    known = "\n".join(c.get("task", "") for t in turns for c in (t.calls or []))  # 이 대화의 앞 지시문 (이미 쓰인 날짜)
    reason = dp.check(original, task, previous, known)
    task = dp.compose(original, task, previous)
    if reason:
        return _blocked("db", task, [], reason, code="TASK_REJECTED")
    return _call("db", task)


def call_analysis_agent_impl(task: str) -> str:
    return _call("analysis", task)


def call_codegen_agent_impl(task: str, refs: list[str] | None = None) -> str:
    return _call("codegen", task, refs)


def build_tools() -> list[StructuredTool]:
    if get_main_settings().db_passthrough:
        db_tool = StructuredTool.from_function(call_db_agent_passthrough_impl, name="call_db_agent",
                                               description=_tool_doc("db", "TOOL_DOC_PASSTHROUGH.md"))
    else:
        db_tool = StructuredTool.from_function(call_db_agent_impl, name="call_db_agent", description=_tool_doc("db"))
    return [
        db_tool,
        StructuredTool.from_function(call_analysis_agent_impl, name="call_analysis_agent", description=_tool_doc("analysis")),
        StructuredTool.from_function(call_codegen_agent_impl, name="call_codegen_agent", description=_tool_doc("codegen")),
    ]
