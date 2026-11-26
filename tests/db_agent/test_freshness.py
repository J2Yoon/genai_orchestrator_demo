"""T1: DB agent 근거의 데이터 반영 시각 (LLM 없음)."""
import sqlite3

from agents.db_agent.knowledge import get_knowledge
from agents.db_agent.notes import build_notes, freshness_text


def _db(tmp_path):
    p = tmp_path / "f.db"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE wafer_yield (wafer_id TEXT, test_time TEXT, total_die INT, good_die INT, yield_pct REAL)")
    con.execute("INSERT INTO wafer_yield VALUES ('W1','2026-11-20 08:00:00',100,90,90), ('W2','2026-11-25 19:15:30',100,80,80)")
    con.execute("CREATE TABLE wafer_history (wafer_id TEXT, step_id TEXT, eqp_id TEXT, chamber TEXT, recipe_id TEXT, track_in TEXT, track_out TEXT)")
    con.execute("INSERT INTO wafer_history VALUES ('W1','S','E','A','R','2026-11-24 10:00:00','2026-11-24 11:43:00')")
    con.commit()
    con.close()
    return p


def test_latest_time_of_tables_read(tmp_path):
    k, db = get_knowledge(), _db(tmp_path)
    assert freshness_text(k, ["wafer_yield"], db) == "EDS 수율 11-25 19:15까지"
    # 시각 컬럼이 없는 테이블(fdc_summary)은 공정 이력 기준, 같은 기준은 한 번만
    assert freshness_text(k, ["wafer_history", "fdc_summary"], db) == "공정 이력 11-24 11:43까지"
    assert freshness_text(k, ["product"], db) == ""  # 마스터 테이블은 시각 없음


def test_note_added_to_db_trace(tmp_path):
    notes = build_notes(get_knowledge(), "SELECT wafer_id, yield_pct FROM wafer_yield WHERE wafer_id = 'W1'", 1,
                        db_path=_db(tmp_path))
    t = [n for n in notes if n.kind == "시점"]
    assert len(t) == 1 and t[0].text == "데이터 반영: EDS 수율 11-25 19:15까지" and t[0].agent == "db"


def test_real_demo_db_has_freshness_for_main_tables():
    k = get_knowledge()
    from contracts.config import get_settings
    db = get_settings().fab_db_path
    for t in ("wafer_yield", "wafer_history", "equipment_event", "lot", "fdc_summary", "defect", "wafer_bin"):
        assert k.latest(db, t), t
