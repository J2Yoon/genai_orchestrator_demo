"""A6 분석 계획 단계 + A7 결과 검사·1회 수정 (가짜 LLM)."""
import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from agents.analysis_agent import planner as pl
from agents.analysis_agent import tools as at
from agents.analysis_agent.agent import build_agent
from agents.analysis_agent.handler import handle, repair_request
from agents.analysis_agent.tools import skill_catalog
from contracts.schemas import AgentRequest, AgentResponse

TABLE = AgentResponse.ok("[조건] x\n```csv\neqp_id,chamber,yield_pct\nETCH-02,CH-A,90.91\nETCH-02,CH-B,78.12\n```")
GOOD = "결론: CH-B 낮음\n핵심 수치: 78.12 vs 90.91\n근거: 1) 비교\n가정과 한계: 2개 챔버"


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


class FakePlanner:
    def __init__(self, plan: pl.AnalysisPlan):
        self.plan = plan

    def with_structured_output(self, *a, **k):
        return self

    def invoke(self, _m):
        return {"parsed": self.plan, "raw": AIMessage(content="", usage_metadata={
            "input_tokens": 5, "output_tokens": 3, "total_tokens": 8}), "parsing_error": None}


class ExplodingAgent:
    def invoke(self, *a, **k):
        raise AssertionError("정보 부족이면 에이전트(=DB)를 부르면 안 된다")


@pytest.fixture
def db(monkeypatch):
    calls = []

    def fake(target, task, input_refs=None, **kw):
        calls.append(task)
        return TABLE

    monkeypatch.setattr(at, "call_agent", fake)
    return calls


def mk_plan(**kw) -> pl.AnalysisPlan:
    base = dict(skill="yield_trend", question="챔버 비교", target=["ETCH-02"])
    base.update(kw)
    return pl.AnalysisPlan(**base)


# ---------------- A6 ----------------
def test_prompt_has_catalog_and_default_period():
    p = pl.build_prompt("2026-11-24", 14, skill_catalog())
    assert "event_impact" in p and "최근 14일(2026-11-10 ~ 2026-11-23)" in p


def test_missing_returns_before_any_db_call(db):
    r = handle(AgentRequest(task="그 챔버 분석해줘", trace_id="tr-pl1", depth=1), agent=ExplodingAgent(),
               planner_model=FakePlanner(mk_plan(missing=["대상"])))
    assert r.error_kind == "missing_info" and r.missing == ["대상"] and "분석할 대상" in r.error
    assert db == []


def test_prompt_does_not_require_target_for_root_cause():
    p = pl.build_prompt("2026-11-24", 14, skill_catalog())
    assert "Fab 전체" in p and "missing이 아니다" in p and "sensor_correlation" in p


def test_plan_is_attached_to_instruction():
    text = pl.to_instruction("원래 지시문", mk_plan(period=pl.PlanPeriod(start="2026-11-16", end="2026-11-22"),
                                                  data_needs=["웨이퍼별 수율"], assumptions=["정상기간 1주"]))
    assert text.startswith("원래 지시문") and "skill: yield_trend" in text and "2026-11-16 ~ 2026-11-22" in text
    assert "정상기간 1주" in text
    assert "웨이퍼별 수율" not in text  # 데이터 목록은 skill을 따른다 (계획의 data_needs는 넣지 않음)


class BrokenPlanner(FakePlanner):
    def invoke(self, _m):
        raise RuntimeError("api down")


def test_planner_failure_falls_back(db):
    agent = fake_agent(("call_db_agent", {"task": "x"}), GOOD)
    r = handle(AgentRequest(task="비교", trace_id="tr-pl2", depth=1), agent=agent, planner_model=BrokenPlanner(mk_plan()))
    assert r.status == "ok"


# ---------------- A7 ----------------
def test_repair_fixes_number(db):
    agent = fake_agent(("call_db_agent", {"task": "x"}), GOOD.replace("90.91", "90.9"), GOOD)
    r = handle(AgentRequest(task="비교", trace_id="tr-rp1", depth=1), agent=agent, planner_model=FakePlanner(mk_plan()))
    assert r.status == "ok" and "90.91" in r.result and "검증 메모" not in r.result


def test_repair_fixes_missing_section(db):
    no_limits = "결론: CH-B 낮음\n핵심 수치: 78.12\n근거: 1) 비교"
    agent = fake_agent(("call_db_agent", {"task": "x"}), no_limits, GOOD)
    r = handle(AgentRequest(task="비교", trace_id="tr-rp2", depth=1), agent=agent, planner_model=FakePlanner(mk_plan()))
    assert "가정과 한계" in r.result


def test_no_repair_when_clean(db):
    # 수정 요청이 가면 두 번째 메시지가 필요하므로, 메시지가 하나뿐이어도 끝나야 한다
    agent = fake_agent(("call_db_agent", {"task": "x"}), GOOD)
    r = handle(AgentRequest(task="비교", trace_id="tr-rp3", depth=1), agent=agent, planner_model=FakePlanner(mk_plan()))
    assert r.status == "ok" and r.result == GOOD


def test_repair_request_text():
    t = repair_request(["90.9"], ["가정과 한계"])
    assert t.startswith("[검증]") and "90.9" in t and "가정과 한계" in t
