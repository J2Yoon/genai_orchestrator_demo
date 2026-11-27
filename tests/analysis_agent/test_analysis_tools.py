"""A3 분석 툴 (가짜 DB agent, LLM 없음)."""
import pytest

from agents.analysis_agent import state as st
from agents.analysis_agent import tools as at
from contracts import store
from contracts.context import request_context
from contracts.schemas import AgentResponse, Artifact

INLINE = AgentResponse.ok(
    "[조건] 2026-11-16~22, ETCH_GATE\n4행, 컬럼: eqp_id, chamber, yield_pct\n```csv\n"
    "eqp_id,chamber,yield_pct\nETCH-01,CH-A,91.28\nETCH-01,CH-B,91.26\nETCH-02,CH-A,90.91\nETCH-02,CH-B,78.12\n```")
MISSING = AgentResponse.fail("기간이 없습니다", kind="missing_info", missing=["기간"])


@pytest.fixture(autouse=True)
def fresh():
    with request_context("tr-at", 1, "analysis"), st.analysis_state("tr-at") as s:
        yield s


@pytest.fixture
def fake_db(monkeypatch):
    calls = []

    def install(*responses):
        queue = list(responses)

        def fake(target, task, input_refs=None, **kw):
            calls.append(task)
            return queue.pop(0) if len(queue) > 1 else queue[0]

        monkeypatch.setattr(at, "call_agent", fake)
        return calls
    return install


def test_inline_table_becomes_data_id(fake_db, fresh):
    fake_db(INLINE)
    out = at.call_db_agent_impl("챔버별 수율")
    assert out.startswith("[조건]") and "data_id: tr-at-r" in out and "4행" in out
    did = next(iter(fresh.data))
    assert len(store.load_result(did)) == 4 and "78.12" in fresh.evidence()


def test_large_result_reuses_result_id(fake_db, fresh):
    import pandas as pd
    rid = store.save_result("tr-db", pd.DataFrame({"wafer_id": [f"W{i}" for i in range(80)], "y": range(80)}))
    fake_db(AgentResponse.ok("[조건] x\n80행 (result_id)", artifacts=[Artifact(kind="result", id=rid, summary="s")]))
    out = at.call_db_agent_impl("웨이퍼별")
    assert f"data_id: {rid}" in out and fresh.data[rid].rows == 80


def test_db_call_limit(fake_db, monkeypatch, fresh):
    monkeypatch.setenv("ANALYSIS_DB_CALL_LIMIT", "2")
    calls = fake_db(INLINE)
    at.call_db_agent_impl("a")
    at.call_db_agent_impl("b")
    assert at.call_db_agent_impl("c").startswith("[상한]") and len(calls) == 2


def test_db_missing_info_is_kept(fake_db, fresh):
    fake_db(MISSING)
    out = at.call_db_agent_impl("수율")
    assert out.startswith("[정보 부족]") and "추측하지 말고" in out and fresh.db_missing_info


def test_describe_and_run_python(fake_db, fresh):
    fake_db(INLINE)
    at.call_db_agent_impl("챔버별 수율")
    did = next(iter(fresh.data))
    assert "yield_pct" in at.describe_data_impl(did)
    assert at.describe_data_impl("tr-other-r000000").startswith("[실패]")
    out = at.run_python_impl(f"df = load('{did}')\nprint(df.loc[df.yield_pct.idxmin(), ['eqp_id','chamber']].tolist())")
    assert "['ETCH-02', 'CH-B']" in out and fresh.python_runs == 1
    bad = at.run_python_impl("import os")
    assert bad.startswith("[실패] [거부]")


def test_python_save_registers(fake_db, fresh):
    fake_db(INLINE)
    at.call_db_agent_impl("x")
    did = next(iter(fresh.data))
    out = at.run_python_impl(f"df = load('{did}')\nsave(df[df.yield_pct < 85], '저수율 챔버')")
    assert "저장됨: tr-at-r" in out and len(fresh.data) == 2


RECORD = {
    "type": "root_cause", "verdict": "cause_found", "period": {"from": "2026-11-16", "to": "2026-11-22"},
    "root_cause": {"step": "ETCH_GATE", "eqp_id": "ETCH-02", "chamber": "CH-B", "evidence": "78.12%"},
    "onset": "2026-11-16", "assumptions": ["저수율 = 기준선 -5%p"],
}


def test_save_analysis_validates_and_checks_names(fake_db, fresh):
    fake_db(INLINE)
    # 조회 전에 저장하면 이름이 근거에 없어 거부
    assert "조회한 데이터에 나오지 않은 이름" in at.save_analysis_impl(RECORD)
    at.call_db_agent_impl("챔버별 수율")  # ETCH-02, CH-B 등장 (ETCH_GATE는 [조건] 줄에서만)
    fresh.evidence_text.append("step ETCH_GATE")
    out = at.save_analysis_impl(RECORD)
    assert out.startswith("저장 완료") and fresh.analysis_ids
    rec = store.load_analysis(fresh.analysis_ids[0])
    assert rec.root_cause.chamber == "CH-B" and rec.source_result_ids == list(fresh.data)[:5]


def test_save_analysis_rejects_bad_thresholds(fresh):
    fresh.evidence_text.append("RF_REFL_PWR")
    bad = dict(RECORD, type="threshold", root_cause=None, thresholds=[{"sensor": "RF_REFL_PWR", "unit": "W", "warn": 20, "hold": 16}])
    assert at.save_analysis_impl(bad).startswith("[실패] 형식 오류")
    hallucinated = dict(RECORD, type="threshold", root_cause=None, thresholds=[{"sensor": "RF_MAGIC", "unit": "W", "warn": 14, "hold": 16}])
    assert "RF_MAGIC" in at.save_analysis_impl(hallucinated)


def test_budget_stops_tools(monkeypatch, fake_db):
    monkeypatch.setenv("ANALYSIS_REQUEST_BUDGET", "0")
    fake_db(INLINE)
    assert at.call_db_agent_impl("x").startswith("[중단]") and at.run_python_impl("print(1)").startswith("[중단]")


def test_search_docs_and_tool_registry():
    assert "[TS-YLD-001]" in at.search_docs_impl("엣지 파티클 반사전력 상승") or "[MAN-ETCH-001]" in at.search_docs_impl("엣지 파티클 반사전력 상승")
    names = [t.name for t in at.build_tools()]
    assert names == ["read_skill", "call_db_agent", "describe_data", "run_python", "search_docs", "make_chart", "save_analysis"]
