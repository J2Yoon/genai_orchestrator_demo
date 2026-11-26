"""R3: 쿼리 크기에 따른 실행 경로 — 큰 결과는 거절하지 않고 저장, 실수 쿼리만 되묻기 (LLM 없음)."""
import pytest

from agents.db_agent import state as st
from agents.db_agent import tools
from agents.db_agent.executor import estimate
from agents.db_agent.knowledge import get_knowledge
from agents.db_agent.settings import get_db_settings, row_cap
from agents.db_agent.sql_guard import check_sql
from contracts import progress as pg
from contracts.config import get_settings
from contracts.context import request_context

K = get_knowledge()
DB = get_settings().fab_db_path


def guard(sql):
    return check_sql(sql, K.allowed_tables(), set(), 5000, known_tables=set(K.tables()))


# ---------------- 명백한 실수: 조인 조건 없음 ----------------
@pytest.mark.parametrize("sql", [
    "SELECT * FROM lot, wafer",
    "SELECT * FROM lot l JOIN wafer w",
    "SELECT * FROM lot l CROSS JOIN wafer w",
    "SELECT * FROM lot l JOIN wafer w ON w.lot_id = l.lot_id JOIN wafer_yield y",
    "SELECT COUNT(*) FROM (SELECT * FROM fdc_summary f, wafer_history h) q",  # 서브쿼리 안
])
def test_cartesian_is_caught(sql):
    g = guard(sql)
    assert not g.ok and g.kind == "cartesian" and "ON" in g.message


@pytest.mark.parametrize("sql", [
    "SELECT * FROM lot l JOIN wafer w ON w.lot_id = l.lot_id",
    "SELECT * FROM lot l JOIN wafer w USING (lot_id)",
    "SELECT * FROM lot l, wafer w WHERE w.lot_id = l.lot_id",
    "SELECT * FROM lot l LEFT JOIN wafer w ON w.lot_id = l.lot_id AND w.slot_no = 1",
    "SELECT * FROM lot",
])
def test_proper_joins_pass(sql):
    assert guard(sql).ok, guard(sql).message


# ---------------- 실행 전 크기 추정 ----------------
def test_estimate_finds_full_scans_with_alias():
    e = estimate(DB, "SELECT * FROM fdc_summary f JOIN wafer_history h ON h.wafer_id = f.wafer_id")
    assert e.full_scans == ["fdc_summary"] and e.scan_rows > 10_000  # 별칭 'f' → 테이블 이름
    assert estimate(DB, "SELECT * FROM fdc_summary WHERE eqp_id = 'ETCH-02'").full_scans == []  # 인덱스 사용
    assert estimate(DB, "SELEC broken").full_scans == []  # 실패해도 막지 않음


# ---------------- 요청자별 상한 ----------------
def test_row_cap_by_requester(monkeypatch):
    cfg = get_db_settings()
    assert row_cap(cfg, 1) == 50_000 and row_cap(cfg, 2) == 1_000_000
    monkeypatch.setenv("DB_MAX_ROWS", "100")
    monkeypatch.setenv("DB_MAX_ROWS_AGENT", "50")  # agent 상한이 더 작게 잘못 설정돼도 사람 상한 아래로는 안 내려감
    assert row_cap(get_db_settings(), 2) == 100


def _run(depth, sql):
    with request_context("tr-r3size001", depth, "db"), st.request_state("tr-r3size001") as s:
        return tools.run_sql_impl(sql), s


def test_agent_request_gets_bigger_cap(monkeypatch):
    monkeypatch.setenv("DB_MAX_ROWS", "100")
    out1, _ = _run(1, "SELECT wafer_id FROM wafer")  # 사람이 직접 → 100행 상한
    assert out1.startswith("[실패:too_many]") and "집계" in out1
    out2, s = _run(2, "SELECT wafer_id FROM wafer")  # 분석 agent가 요청 → 큰 상한
    assert out2.startswith("성공:") and len(s.last_ok_df) > 100


def test_cartesian_via_tool_is_fixable_not_refusal():
    out, s = _run(1, "SELECT * FROM lot, wafer")
    assert out.startswith("[실패:cartesian]") and not s.safety_violation and not s.stopped


def test_big_scan_is_announced_not_blocked(monkeypatch):
    monkeypatch.setenv("DB_BIG_SCAN_ROWS", "1000")
    out, s = _run(2, "SELECT f.wafer_id, h.track_in FROM fdc_summary f JOIN wafer_history h ON h.wafer_id = f.wafer_id")
    assert out.startswith("성공:")
    labels = [e["label"] for e in pg.read("tr-r3size001")]
    assert any("큰 조회" in x for x in labels)
