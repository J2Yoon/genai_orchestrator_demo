"""독립적인 하위 호출 동시 실행 (LLM 없음) — docs/parallel_calls_plan.md."""
import threading
import time

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from agents.main_agent import state as st
from agents.main_agent import tools as mt
from agents.main_agent.agent import build_agent
from contracts.schemas import AgentResponse


class Fake(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def calls(*tasks, name="call_db_agent"):
    return AIMessage(content="", tool_calls=[{"name": name, "args": {"task": t}, "id": f"c{i}"} for i, t in enumerate(tasks)])


def run(msgs, message, trace="tr-00000000pa"):
    agent = build_agent(model=Fake(messages=iter(msgs)))
    with st.turn_state(trace, "", message):
        started = time.perf_counter()
        agent.invoke({"messages": [{"role": "user", "content": message}]}, config={"configurable": {"thread_id": trace}})
        return st.current(), time.perf_counter() - started


def test_two_independent_calls_run_together_and_keep_order(monkeypatch):
    delay = {"D1X 제품 수율 조회": 0.5, "D1Y 제품 수율 조회": 0.1}  # 뒤 호출이 먼저 끝난다

    def slow(agent, task, refs, timeout=None):
        key = task.split("\n")[-1]
        time.sleep(delay[key])
        return AgentResponse.ok(f"결과 {key}")

    monkeypatch.setattr(mt, "call_agent", slow)
    s, elapsed = run([calls("D1X 제품 수율 조회", "D1Y 제품 수율 조회"), AIMessage(content="끝")], "D1X와 D1Y 제품 수율 조회")
    assert elapsed < 0.58  # 차례로 하면 0.6초 이상
    assert [x.task.split("\n")[-1] for x in s.steps] == ["D1X 제품 수율 조회", "D1Y 제품 수율 조회"]  # 낸 순서 (끝난 순서 아님)
    assert s.subcalls == 2 and "order" not in s.steps[0].to_dict()


def test_call_limit_is_exact_under_concurrency(monkeypatch):
    monkeypatch.setenv("MAIN_MAX_SUBCALLS", "2")
    from agents.main_agent import settings as ms
    if hasattr(ms.get_main_settings, "cache_clear"):
        ms.get_main_settings.cache_clear()
    sent = []
    gate = threading.Lock()

    def slow(agent, task, refs, timeout=None):
        with gate:
            sent.append(task)
        time.sleep(0.2)
        return AgentResponse.ok("ok")

    monkeypatch.setattr(mt, "call_agent", slow)
    s, _ = run([calls("A 제품 수율 조회", "B 제품 수율 조회", "C 제품 수율 조회"), AIMessage(content="끝")],
               "A, B, C 제품 수율 조회", trace="tr-00000000pb")
    assert len(sent) == 2 and s.subcalls == 2
    assert sorted(x.status for x in s.steps) == ["blocked", "ok", "ok"]
    assert [x.error for x in s.steps if x.status == "blocked"] == [{"code": "CALL_LIMIT"}]


def test_codegen_waits_for_running_analysis(monkeypatch):
    started = threading.Event()

    def slow(agent, task, refs, timeout=None):
        started.set()
        time.sleep(0.3)
        return AgentResponse.ok("분석 끝")

    monkeypatch.setattr(mt, "call_agent", slow)
    with st.turn_state("tr-00000000pc", "", "분석하고 코드도"):
        s = st.current()
        t = threading.Thread(target=lambda: (st._state.set(s), mt.call_analysis_agent_impl("원인 분석")))
        t.start()
        started.wait(2)
        out = mt.call_codegen_agent_impl("인터록 코드 생성")  # 분석이 도는 중에 함께 나옴
        t.join()
        assert out.startswith("[차단] 분석이 아직 끝나지 않았다")
        assert [(x.agent, x.status) for x in s.steps] == [("analysis", "ok"), ("codegen", "blocked")]


def test_prompt_allows_independent_calls_together():
    from agents.main_agent.prompts import build_system_prompt
    p = build_system_prompt("2026-11-24")
    assert "한 응답에서 함께" in p and "분석 → 코드 생성은 항상 차례로" in p


def test_db_prompts_scope_split_requests_to_interpretation():
    """B46: 질문을 여러 요청으로 나누면 원문에는 다른 요청 몫의 대상도 있다 — DB는 해석이 가리키는 것만 본다."""
    from agents.db_agent.knowledge import get_knowledge
    from agents.db_agent.prompts import build_system_prompt
    from agents.db_agent.structurer import STRUCTURER_PROMPT
    assert "[Main 해석]이 가리키는 것만 조회한다" in STRUCTURER_PROMPT and "다른 요청의 몫" in STRUCTURER_PROMPT
    assert "[Main 해석]이 가리키는 것만" in build_system_prompt(get_knowledge().prompt_block(), "2026-11-24")


def test_analysis_db_call_limit_exact(monkeypatch):
    from agents.analysis_agent import state as ast
    from agents.analysis_agent import tools as at
    monkeypatch.setenv("ANALYSIS_DB_CALL_LIMIT", "2")
    monkeypatch.setattr(at, "call_agent", lambda *a, **k: (time.sleep(0.15), AgentResponse.ok("[조건] x\n값 없음"))[1])
    with ast.analysis_state("tr-00000000pd") as s:
        outs = []
        ths = [threading.Thread(target=lambda: (ast._state.set(s), outs.append(at.call_db_agent_impl("조회")))) for _ in range(4)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        assert s.db_calls == 2 and sum(o.startswith("[상한]") for o in outs) == 2
