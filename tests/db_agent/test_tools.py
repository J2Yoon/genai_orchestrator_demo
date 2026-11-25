"""D3 툴 5종과 상한·예산 (LLM 없음)."""
import pytest

from agents.db_agent import state as st
from agents.db_agent.tools import (
    TOOLS,
    describe_table_impl,
    list_tables_impl,
    probe_values_impl,
    run_sql_impl,
    run_template_impl,
)


@pytest.fixture(autouse=True)
def fresh_state():
    with st.request_state("tr-test") as s:
        yield s


def test_langchain_tools_registered():
    assert [t.name for t in TOOLS] == ["list_tables", "describe_table", "probe_values", "run_template", "run_sql"]
    assert "WHERE에 문자열" in TOOLS[2].description  # 원본 작업 1-1 문구


def test_list_and_describe():
    assert "wafer_history" in list_tables_impl()
    d = describe_table_impl("wafer_history")
    assert "track_in" in d and "조인" in d
    assert describe_table_impl("sqlite_master").startswith("[실패]")


def test_probe_values_modes(fresh_state):
    assert "CH-B" in probe_values_impl("equipment", "chamber")
    assert "2026-11-02" in probe_values_impl("wafer_history", "track_in")  # datetime → 범위
    assert probe_values_impl("lot", "lot_id").startswith("[실패]")  # search 필요
    assert "LT1120-02" in probe_values_impl("lot", "lot_id", search="LT1120")
    assert probe_values_impl("wafer_yield", "yield_pct").startswith("[거부]")
    assert "포함하는 값이 없다" in probe_values_impl("lot", "lot_id", search="LT9999")
    assert fresh_state.probe_count == 4  # 거부·실패는 세지 않음


def test_probe_limit(monkeypatch, fresh_state):
    monkeypatch.setenv("DB_PROBE_LIMIT", "2")
    probe_values_impl("equipment", "chamber")
    probe_values_impl("equipment", "eqp_id")
    assert probe_values_impl("equipment", "eqp_type").startswith("[상한]")


def test_template_lot_yield(fresh_state):
    out = run_template_impl("lot_yield", {"lot_id": "LT1120-02"})
    assert out.startswith("성공") and "91.34" in out
    assert fresh_state.last_ok_df.iloc[0]["yield_pct"] == 91.34
    assert "필요한 파라미터" in run_template_impl("chamber_yield", {"step_id": "ETCH_GATE"})
    assert run_template_impl("nope", {}).startswith("[실패]")


def test_template_chamber_yield_matches_eval_m02():
    out = run_template_impl("chamber_yield", {"step_id": "ETCH_GATE", "start": "2026-11-16", "end_exclusive": "2026-11-23"})
    assert "78.12" in out and "91.28" in out


def test_run_sql_success_and_state(fresh_state):
    out = run_sql_impl("SELECT eqp_id, chamber FROM equipment WHERE eqp_type = 'ETCH'")
    assert out.startswith("성공: 4행") and "```csv" in out
    assert len(fresh_state.last_ok_df) == 4 and "LIMIT" in fresh_state.last_ok_sql.upper()


def test_run_sql_safety_stops_everything(fresh_state):
    out = run_sql_impl("DELETE FROM lot")
    assert out.startswith("[거부]") and fresh_state.safety_violation
    assert run_sql_impl("SELECT 1 FROM lot").startswith("[중단]")
    assert probe_values_impl("equipment", "chamber").startswith("[중단]")


def test_retry_limit_and_history(monkeypatch, fresh_state):
    monkeypatch.setenv("DB_MAX_RETRIES", "2")
    first = run_sql_impl("SELECT nope FROM lot")
    assert first.startswith("[실패:no_such_column]") and "describe_table" in first
    second = run_sql_impl("SELECT nope2 FROM lot")
    assert "#1" in second and "#2" in second  # 이전 시도 전부 전달
    third = run_sql_impl("SELECT nope3 FROM lot")
    assert third.startswith("[중단]") and fresh_state.stopped


def test_empty_recheck_once(fresh_state):
    first = run_sql_impl("SELECT * FROM equipment WHERE chamber = 'B'")
    assert "probe_values로 확인" in first
    second = run_sql_impl("SELECT * FROM equipment WHERE chamber = 'b'")
    assert "0건이 답이다" in second and "probe" not in second.split("0건이 답이다")[1]


def test_budget(monkeypatch):
    monkeypatch.setenv("DB_REQUEST_BUDGET", "0")
    assert run_sql_impl("SELECT 1 FROM lot").startswith("[중단]")
