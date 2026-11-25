"""M1~M3: Main 툴·세션·/chat 전체 경로. LLM과 하위 agent는 모두 가짜."""
import json

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from agents.main_agent import session as sess
from agents.main_agent import state as st
from agents.main_agent import tools as mt
from agents.main_agent.agent import build_agent
from agents.main_agent.prompts import build_system_prompt
from agents.main_agent.server import handle_chat
from contracts import store
from contracts.analysis_schema import AnalysisRecord
from contracts.config import get_settings
from contracts.context import get_depth, get_trace_id, request_context
from contracts.schemas import AgentResponse, Artifact

DEMO_A1 = get_settings().mock_data_dir / "mock_responses" / "tr-demo-a1.json"


@pytest.fixture(autouse=True)
def clean():
    sess.reset_sessions()


@pytest.fixture
def analysis_in_store():
    store.save_analysis(AnalysisRecord.model_validate(json.loads(DEMO_A1.read_text(encoding="utf-8"))))
    return "tr-demo-a1"


class FakeSubAgents:
    """call_agent 대체. 호출을 기록하고 정해진 응답을 돌려준다."""

    def __init__(self, responses: dict[str, AgentResponse | list[AgentResponse]]):
        self.responses = {k: (v if isinstance(v, list) else [v]) for k, v in responses.items()}
        self.calls: list[dict] = []

    def __call__(self, target, task, input_refs=None, **kw):
        self.calls.append({"target": target, "task": task, "refs": input_refs or [],
                           "trace_id": get_trace_id(), "depth": get_depth()})
        queue = self.responses[target]
        return queue.pop(0) if len(queue) > 1 else queue[0]


@pytest.fixture
def subs(monkeypatch):
    def install(responses):
        fake = FakeSubAgents(responses)
        monkeypatch.setattr(mt, "call_agent", fake)
        return fake
    return install


class FakeToolModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def fake_agent(*steps):
    msgs = []
    for i, step in enumerate(steps):
        if isinstance(step, str):
            msgs.append(AIMessage(content=step))
        else:
            msgs.append(AIMessage(content="", tool_calls=[{"name": step[0], "args": step[1], "id": f"c{i}"}]))
    return build_agent(model=FakeToolModel(messages=iter(msgs)))


DB_OK = AgentResponse.ok("[조건] LT1120-02\n1행\n```csv\nyield_pct\n91.34\n```")
ANALYSIS_OK = AgentResponse.ok("결론: ETCH-02 CH-B 78.12%", artifacts=[
    Artifact(kind="analysis", id="tr-demo-a1", summary="원인 ETCH-02/CH-B")])
CODE_OK = AgentResponse.ok("FdcInterlock 생성, 테스트 통과")
MISSING = AgentResponse.fail("대상이 필요합니다. 제품: D1X-8G, N2Y-512", kind="missing_info", missing=["대상"])


# ---------------- M1: 툴 ----------------
def test_tool_docs_loaded_from_each_agent():
    tools = {t.name: t for t in mt.build_tools()}
    assert set(tools) == {"call_db_agent", "call_analysis_agent", "call_codegen_agent"}
    assert "언제 쓰지 않는가" in tools["call_db_agent"].description
    assert "refs" in tools["call_codegen_agent"].args


def test_tool_records_step_and_propagates_context(subs):
    fake = subs({"db": DB_OK})
    with request_context("tr-m1", 0, "main"), st.turn_state("tr-m1", "s1") as s:
        out = mt.call_db_agent_impl("LT1120-02 Lot 수율 조회")
    assert "91.34" in out and fake.calls[0]["trace_id"] == "tr-m1" and fake.calls[0]["depth"] == 0
    step = s.steps[0].to_dict()
    assert step["agent"] == "db" and step["task"] == "LT1120-02 Lot 수율 조회" and step["status"] == "ok"
    assert step["output"] == out and step["refs"] == []


def test_subcall_limit(subs, monkeypatch):
    monkeypatch.setenv("MAIN_MAX_SUBCALLS", "2")
    fake = subs({"db": DB_OK})
    with request_context("tr", 0, "main"), st.turn_state("tr", "s") as s:
        mt.call_db_agent_impl("a")
        mt.call_db_agent_impl("b")
        third = mt.call_db_agent_impl("c")
    assert third.startswith("[중단]") and len(fake.calls) == 2 and s.steps[-1].status == "blocked"


def test_unknown_ref_blocked_and_known_ref_passes(subs, analysis_in_store):
    fake = subs({"codegen": CODE_OK})
    with request_context("tr", 0, "main"), st.turn_state("tr", "s") as s:
        blocked = mt.call_codegen_agent_impl("인터록", refs=["tr-fake-a999999"])
        ok = mt.call_codegen_agent_impl("인터록", refs=[analysis_in_store])
    assert blocked.startswith("[차단]") and len(fake.calls) == 1
    assert fake.calls[0]["refs"] == ["tr-demo-a1"] and s.steps[1].refs == ["tr-demo-a1"] and "FdcInterlock" in ok


def test_error_kinds_become_step_status(subs):
    subs({"db": MISSING})
    with request_context("tr", 0, "main"), st.turn_state("tr", "s") as s:
        out = mt.call_db_agent_impl("수율")
    assert out.startswith("[정보 부족]") and s.steps[0].status == "missing_info"


# ---------------- M2: 세션 ----------------
def test_session_memo_and_expired_artifacts(analysis_in_store):
    s = sess.get_session("s2")
    s.register([{"kind": "analysis", "id": "tr-demo-a1", "summary": "원인"},
                {"kind": "result", "id": "tr-gone-r000000", "summary": "만료된 결과"}])
    s.record_turn("분석해줘", [{"agent": "analysis", "task": "2026-11-16~22 수율 하락 원인", "refs": [], "status": "ok"}])
    memo = s.memo(2)
    assert "tr-demo-a1" in memo and "tr-gone" not in memo and "2026-11-16~22 수율 하락 원인" in memo
    assert "tr-gone-r000000" not in s.artifacts


def test_clarify_streak():
    s = sess.get_session("s3")
    miss = [{"agent": "db", "task": "t", "refs": [], "status": "missing_info"}]
    s.record_turn("수율", miss)
    assert s.clarify_streak == 1 and "되묻기가" not in s.memo(2)
    s.record_turn("그거", miss)
    assert s.clarify_streak == 2 and "더 묻지 말고" in s.memo(2)
    s.record_turn("D1X 지난주", [{"agent": "db", "task": "t", "refs": [], "status": "ok"}])
    assert s.clarify_streak == 0


# ---------------- M3: /chat 전체 경로 ----------------
def test_prompt_has_rules_and_date():
    p = build_system_prompt("2026-11-24")
    assert "2026-11-24" in p and "수치와 결론을 바꾸지 않는다" in p and "완결된 지시문" in p


def test_chat_pattern_a(subs):
    subs({"db": DB_OK})
    agent = fake_agent(("call_db_agent", {"task": "LT1120-02 Lot의 수율 조회"}), "LT1120-02 Lot 수율은 91.34%입니다.")
    r = handle_chat("LT1120-02 Lot 수율 알려줘", "sa", agent=agent)
    assert r["answer"].endswith("91.34%입니다.") and [x["agent"] for x in r["steps"]] == ["db"]
    assert r["trace_id"].startswith("tr-") and r["session_id"] == "sa"


def test_chat_pattern_d_passes_analysis_id(subs, analysis_in_store):
    fake = subs({"analysis": ANALYSIS_OK, "codegen": CODE_OK})
    agent = fake_agent(
        ("call_analysis_agent", {"task": "2026-11-16 ~ 2026-11-22 수율 하락 원인 분석"}),
        ("call_codegen_agent", {"task": "ETCH-02 CH-B RF_REFL_PWR FDC 인터록 생성", "refs": ["tr-demo-a1"]}),
        "원인은 ETCH-02 CH-B이고 인터록을 만들었습니다.",
    )
    r = handle_chat("지난주 수율 하락 원인 찾아서 인터록 만들어줘", "sd", agent=agent)
    assert [x["agent"] for x in r["steps"]] == ["analysis", "codegen"]
    assert r["steps"][1]["refs"] == ["tr-demo-a1"] and fake.calls[1]["refs"] == ["tr-demo-a1"]
    assert r["artifacts"][0]["id"] == "tr-demo-a1"
    assert {c["trace_id"] for c in fake.calls} == {r["trace_id"]}  # 한 요청 = 한 trace_id


def test_chat_multi_turn_memo_carries_artifact(subs, analysis_in_store):
    subs({"analysis": ANALYSIS_OK, "codegen": CODE_OK})
    handle_chat("원인 분석해줘", "sm", agent=fake_agent(("call_analysis_agent", {"task": "수율 하락 원인"}), "분석 결과입니다."))
    seen = {}

    class Spy:
        def __init__(self, inner):
            self.inner = inner

        def get_state(self, config):
            return self.inner.get_state(config)

        def invoke(self, payload, config=None):
            seen["content"] = payload["messages"][0]["content"]
            return self.inner.invoke(payload, config=config)

    agent2 = fake_agent(("call_codegen_agent", {"task": "인터록", "refs": ["tr-demo-a1"]}), "코드를 만들었습니다.")
    r = handle_chat("그 분석으로 코드 만들어줘", "sm", agent=Spy(agent2))
    assert "[대화 메모]" in seen["content"] and "tr-demo-a1" in seen["content"] and "수율 하락 원인" in seen["content"]
    assert seen["content"].endswith("[사용자]\n그 분석으로 코드 만들어줘")
    assert [x["agent"] for x in r["steps"]] == ["codegen"]


def test_chat_clarify_and_no_tool_chitchat(subs):
    subs({"db": MISSING})
    r = handle_chat("수율 보여줘", "sc", agent=fake_agent(("call_db_agent", {"task": "수율 조회"}), "어느 제품의 수율을 볼까요?"))
    assert r["steps"][0]["status"] == "missing_info" and r["answer"].endswith("?")
    assert sess.get_session("sc").clarify_streak == 1
    r = handle_chat("안녕", "sg", agent=fake_agent("안녕하세요. 조회·분석·코드 생성을 도와드려요."))
    assert r["steps"] == [] and r["artifacts"] == []


def test_chat_survives_agent_exception(subs):
    class Boom:
        def get_state(self, config):
            raise RuntimeError

        def invoke(self, *a, **k):
            raise RuntimeError("llm down")

    r = handle_chat("질문", "se", agent=Boom())
    assert "처리하지 못했습니다" in r["answer"] and r["steps"] == []
