"""R2: 테이블 등급별 접근 규칙 — 원시(raw) 테이블은 범위 조건이 있을 때만, 부서별 등급 (LLM 없음)."""
import sqlite3

import pytest

from agents.db_agent import state as st
from agents.db_agent.knowledge import get_knowledge
from agents.db_agent.sql_guard import check_sql
from contracts import tool_hooks as th
from contracts.config import get_settings
from contracts.context import request_context
from contracts.schemas import UserInfo

K = get_knowledge()
SCOPES = K.raw_scopes()


def guard(sql):
    return check_sql(sql, K.allowed_tables(), K.sensitive_columns(), 5000, known_tables=set(K.tables()), raw_scopes=SCOPES)


def test_schema_tiers():
    assert K.tier("sensor_trace") == "raw" and K.tier("fdc_summary") == "summary"
    assert "sensor_trace" in SCOPES and SCOPES["sensor_trace"]["max_days"] == 3
    assert not K.diff_with_db(get_settings().fab_db_path)  # yaml ↔ 실제 DB 일치 (sensor_trace 포함)


@pytest.mark.parametrize("sql", [
    "SELECT * FROM fdc_summary",  # 요약은 자유
    "SELECT ts, value FROM sensor_trace WHERE wafer_id = 'LT1117-04-W06'",
    "SELECT ts, value FROM sensor_trace WHERE wafer_id IN ('LT1117-04-W06', 'LT1117-04-W07') AND sensor_id = 'RF_REFL_PWR'",
    "SELECT * FROM sensor_trace WHERE eqp_id = 'ETCH-02' AND ts >= '2026-11-17' AND ts < '2026-11-19'",
    "SELECT * FROM sensor_trace WHERE eqp_id = 'ETCH-02' AND ts BETWEEN '2026-11-17 00:00:00' AND '2026-11-19 23:59:59'",
    "SELECT t.ts FROM sensor_trace t JOIN wafer_yield y ON y.wafer_id = t.wafer_id WHERE t.wafer_id = 'LT1117-04-W06'",
    "WITH b AS (SELECT * FROM sensor_trace WHERE wafer_id = 'LT1117-04-W06') SELECT AVG(value) FROM b",
])
def test_scoped_or_summary_allowed(sql):
    g = guard(sql)
    assert g.ok, g.message


@pytest.mark.parametrize("sql,why", [
    ("SELECT * FROM sensor_trace", "조건 없음"),
    ("SELECT * FROM sensor_trace WHERE eqp_id = 'ETCH-02'", "설비만, 기간 없음"),
    ("SELECT * FROM sensor_trace WHERE eqp_id = 'ETCH-02' AND ts >= '2026-11-09'", "기간 끝 없음"),
    ("SELECT * FROM sensor_trace WHERE eqp_id = 'ETCH-02' AND ts >= '2026-11-09' AND ts < '2026-11-23'", "기간 14일 > 3일"),
    ("SELECT * FROM sensor_trace WHERE wafer_id = 'A' OR eqp_id = 'ETCH-02'", "OR은 범위로 인정 안 함"),
    ("SELECT * FROM sensor_trace WHERE wafer_id IN (SELECT wafer_id FROM wafer_yield)", "서브쿼리 IN은 전체일 수 있음"),
    ("SELECT * FROM sensor_trace t JOIN fdc_summary f ON f.wafer_id = t.wafer_id WHERE f.wafer_id = 'A'", "다른 테이블 조건"),
    ("SELECT * FROM fdc_summary WHERE wafer_id IN (SELECT wafer_id FROM sensor_trace)", "서브쿼리 안의 원시 테이블"),
])
def test_unscoped_raw_needs_scope(sql, why):
    g = guard(sql)
    assert not g.ok and g.kind == "needs_scope" and "sensor_trace" in g.message, why


def test_scope_message_explains_period():
    g = guard("SELECT * FROM sensor_trace WHERE eqp_id = 'ETCH-02' AND ts >= '2026-11-09' AND ts < '2026-11-23'")
    assert "2026-11-09" in g.message and "3일" in g.message


def test_raw_tables_reported_when_ok():
    assert guard("SELECT * FROM sensor_trace WHERE wafer_id = 'X'").raw_tables == ("sensor_trace",)
    assert guard("SELECT * FROM fdc_summary").raw_tables == ()


def test_forbidden_tier_hidden_and_rejected(monkeypatch):
    schema = dict(K.schema)
    schema["tables"] = {**K.schema["tables"], "wafer_bin": {**K.schema["tables"]["wafer_bin"], "tier": "forbidden"}}
    monkeypatch.setattr(K, "schema", schema)
    assert "wafer_bin" not in K.allowed_tables()
    g = check_sql("SELECT * FROM wafer_bin", K.allowed_tables(), set(), 5000, known_tables=set(K.tables()))
    assert not g.ok and g.kind == "safety"


def test_dept_tiers():
    assert th.dept_allowed_tiers(UserInfo(user_id="c", dept="회로설계")) == {"summary"}
    assert th.dept_allowed_tiers(UserInfo(user_id="p", dept="공정설계")) == {"summary", "raw"}
    assert th.dept_allowed_tiers(None) == {"summary", "raw"}


def _run_sql_as(user, sql):
    from agents.db_agent import tools
    with request_context("tr-r2tier001", 1, "db", user), th.track_denials() as denied, st.request_state("tr-r2tier001") as s:
        out = tools.run_sql_impl(sql)
        return out, s, list(denied)


def test_raw_denied_for_summary_only_dept():
    out, s, denied = _run_sql_as(UserInfo(user_id="circuit01", dept="회로설계"),
                                 "SELECT ts, value FROM sensor_trace WHERE wafer_id = 'LT1117-04-W06'")
    assert out.startswith("[거부]") and "원시" in out and s.safety_violation and denied[0]["rule"] == "tier:raw"
    rows = [r for r in th.read_audit() if r.get("rule") == "tier:raw"]
    assert rows and rows[-1]["user_id"] == "circuit01"


def test_raw_runs_for_allowed_dept_and_real_data():
    out, s, denied = _run_sql_as(UserInfo(user_id="proc01", dept="공정설계"),
                                 "SELECT seq, value FROM sensor_trace WHERE wafer_id = 'LT1117-04-W06' AND sensor_id = 'RF_REFL_PWR'")
    assert out.startswith("성공: 20행") and not denied
    con = sqlite3.connect(f"file:{get_settings().fab_db_path}?mode=ro", uri=True)
    mx = con.execute("SELECT max_val FROM fdc_summary WHERE wafer_id='LT1117-04-W06' AND step_id='ETCH_GATE' AND sensor_id='RF_REFL_PWR'").fetchone()[0]
    assert s.last_ok_df["value"].max() == pytest.approx(mx, abs=1e-3)  # 원시 최대값 = 요약의 max_val


def test_splitting_period_is_blocked():  # B35: 7일을 3일씩 나눠 조회해 상한을 피하고, 마지막 조회만 답이 되던 문제
    from agents.db_agent import tools
    q = ("SELECT ts, value FROM sensor_trace WHERE eqp_id = 'ETCH-02' AND chamber = 'CH-B' AND sensor_id = 'RF_REFL_PWR' "
         "AND ts >= '{a}' AND ts < '{b}'")
    with request_context("tr-r2split01", 1, "db", None), st.request_state("tr-r2split01") as s:
        first = tools.run_sql_impl(q.format(a="2026-11-17", b="2026-11-20"))
        second = tools.run_sql_impl(q.format(a="2026-11-20", b="2026-11-23"))
        same_again = tools.run_sql_impl("SELECT COUNT(*) FROM sensor_trace WHERE wafer_id = 'LT1117-04-W06'")
    assert first.startswith("성공") and s.raw_days == 3
    assert second.startswith("[실패:needs_scope]") and "나눠" in second
    assert same_again.startswith("성공")  # 웨이퍼로 좁힌 조회는 기간 누적과 무관


def test_wafer_scope_reports_zero_days():
    assert guard("SELECT * FROM sensor_trace WHERE wafer_id = 'X'").raw_days == 0
    assert guard("SELECT * FROM sensor_trace WHERE eqp_id = 'ETCH-02' AND ts >= '2026-11-17' AND ts < '2026-11-18'").raw_days == 1


def test_unscoped_raw_via_tool_gives_guidance():
    out, s, denied = _run_sql_as(UserInfo(user_id="proc01", dept="공정설계"), "SELECT * FROM sensor_trace")
    assert out.startswith("[실패:needs_scope]") and "[정보 부족]" in out and not s.safety_violation and not denied
