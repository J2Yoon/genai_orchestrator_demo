"""A5 분석 핸들러 전체 경로 — 가짜 LLM + 가짜 DB agent."""
import json

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from agents.analysis_agent import tools as at
from agents.analysis_agent.agent import build_agent
from agents.analysis_agent.handler import handle, number_mismatch
from agents.analysis_agent.prompts import build_system_prompt
from contracts import store
from contracts.config import get_settings
from contracts.schemas import AgentRequest, AgentResponse

TABLE = AgentResponse.ok(
    "[조건] 2026-11-16~22, ETCH_GATE\n4행\n```csv\neqp_id,chamber,yield_pct\n"
    "ETCH-01,CH-A,91.28\nETCH-01,CH-B,91.26\nETCH-02,CH-A,90.91\nETCH-02,CH-B,78.12\n```")
FINAL = ("결론: ETCH_GATE / ETCH-02 / CH-B 수율 저하\n핵심 수치: CH-B 78.12%, CH-A 90.91%\n"
         "근거: 1) 공통성 [SOP-YLD-002]\n가정과 한계: 4개 챔버 비교\n산출물: 자동")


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


@pytest.fixture(autouse=True)
def no_planner(monkeypatch):
    """이 파일은 계획 단계 없는 경로만 본다 (계획은 test_planner_repair.py)."""
    monkeypatch.setenv("ANALYSIS_FEATURE_PLANNER", "false")


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(at, "call_agent", lambda target, task, input_refs=None, **kw: TABLE)


def _summary(trace_id):
    path = get_settings().shared_dir / "logs" / "analysis.jsonl"
    rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]
    return [r for r in rows if r.get("trace_id") == trace_id and r["event"] == "summary"][-1]


def test_prompt():
    p = build_system_prompt("2026-11-24", 14)
    assert "지난주: 2026-11-16 ~ 2026-11-22" in p and "최근 14일" in p and "가정과 한계" in p


def test_full_path_saves_analysis_and_logs(db):
    record = {"type": "root_cause", "verdict": "cause_found", "period": {"from": "2026-11-16", "to": "2026-11-22"},
              "root_cause": {"step": "ETCH_GATE", "eqp_id": "ETCH-02", "chamber": "CH-B", "evidence": "78.12"},
              "onset": "2026-11-16"}
    agent = fake_agent(
        ("read_skill", {"name": "root_cause_commonality"}),
        ("call_db_agent", {"task": "챔버별 수율"}),
        ("run_python", {"code": "print('ok')"}),
        ("save_analysis", {"record": record}),
        FINAL,
    )
    r = handle(AgentRequest(task="원인 분석", trace_id="tr-ah1", depth=1), agent=agent)
    assert r.status == "ok" and r.result.startswith("결론")
    kinds = [a.kind for a in r.artifacts]
    assert kinds[0] == "analysis" and "result" in kinds
    rec = store.load_analysis(r.artifacts[0].id)
    assert rec.verdict == "cause_found" and rec.skill == "root_cause_commonality"
    s = _summary("tr-ah1")
    assert s["db_calls"] == 1 and s["python_runs"] == 1 and s["skill"] == "root_cause_commonality"
    assert s["verdict"] == "cause_found" and s["number_mismatch"] == 0 and s["sections_missing"] == []


def test_missing_info_without_db_call():
    r = handle(AgentRequest(task="그 챔버 분석해줘", trace_id="tr-ah2", depth=1),
               agent=fake_agent("[정보 부족] 어떤 설비·챔버인지 필요합니다. 후보: ETCH-01, ETCH-02"))
    assert r.error_kind == "missing_info" and r.error.startswith("[정보 부족]")
    assert _summary("tr-ah2")["db_calls"] == 0


def test_number_mismatch_detected(db):
    # 1회 수정 요청에도 같은 답을 내면 미해결로 남고 응답에 검증 메모가 붙는다
    wrong = FINAL.replace("90.91", "90.5")
    agent = fake_agent(("call_db_agent", {"task": "x"}), wrong, wrong)
    r = handle(AgentRequest(task="q", trace_id="tr-ah3", depth=1), agent=agent)
    s = _summary("tr-ah3")
    assert s["number_mismatch"] == 1 and s["mismatched"] == ["90.5"] and s["repaired"] is True
    assert "검증 메모" in r.result and "90.5" in r.result.split("검증 메모")[1]


def test_number_mismatch_unit():
    assert number_mismatch("78.12%와 14.0W", "x 78.12 y 14.0") == []
    assert number_mismatch("78.1%", "78.12") == ["78.1"]


def test_cutoffs_are_not_claims():
    assert number_mismatch("p < 0.001, |ρ|<0.05, ρ ≥ 0.5", "") == []
    assert number_mismatch("ρ=-0.529 (p < 0.001)", "rho -0.529") == []


def test_strip_preamble():
    from agents.analysis_agent.handler import strip_preamble
    assert strip_preamble("확인되었습니다. 다시 씁니다.\n\n## 결론\nA").startswith("## 결론")
    assert strip_preamble("결론: A\n핵심 수치") == "결론: A\n핵심 수치"
