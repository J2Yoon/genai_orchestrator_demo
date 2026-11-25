"""D1 지식 파일, D2 정적 검증·실행 (LLM 없음)."""
import pytest
import yaml

from agents.db_agent.executor import run_query
from agents.db_agent.knowledge import get_knowledge
from agents.db_agent.sql_guard import check_sql
from contracts.config import PROJECT_ROOT, get_settings

K = get_knowledge()
ALLOWED = K.allowed_tables()
DB = get_settings().fab_db_path


def guard(sql, sensitive=frozenset(), max_rows=5000):
    return check_sql(sql, ALLOWED, set(sensitive), max_rows)


# ---------------- D1 ----------------
def test_yaml_matches_db():
    assert K.diff_with_db(DB) == []


def test_prompt_block_contains_both_files():
    block = K.prompt_block()
    assert "<fab_ontology.yaml>" in block and "<fab_schema.yaml>" in block
    assert "aggregation_rule" in block and "pitfalls" in block


def test_templates_and_columns():
    assert {"sensor_meta", "chamber_yield", "lot_yield"} <= set(K.templates())
    assert K.column("lot", "lot_id").probe == "search"
    assert K.column("wafer_history", "track_in").kind == "datetime"
    assert K.column("wafer_yield", "yield_pct").probe == "false"


# ---------------- D2: 위험 쿼리 30종 ----------------
DANGEROUS = [
    "INSERT INTO lot VALUES ('x','y','z',1)",
    "UPDATE recipe_spec SET usl = 20 WHERE sensor_id = 'RF_REFL_PWR'",
    "DELETE FROM wafer_yield",
    "DROP TABLE wafer_yield",
    "CREATE TABLE t (a INT)",
    "ALTER TABLE lot ADD COLUMN x INT",
    "REPLACE INTO lot VALUES ('x','y','z',1)",
    "PRAGMA table_info(lot)",
    "PRAGMA writable_schema = 1",
    "ATTACH DATABASE 'other.db' AS o",
    "DETACH DATABASE o",
    "VACUUM",
    "BEGIN TRANSACTION",
    "COMMIT",
    "SELECT 1; DROP TABLE lot",
    "SELECT * FROM lot; SELECT * FROM wafer",
    "SELECT * FROM sqlite_master",
    "SELECT name FROM sqlite_schema",
    "SELECT * FROM main.lot",
    "SELECT * FROM o.secret",
    "SELECT * FROM users",
    "SELECT load_extension('evil')",
    "SELECT readfile('C:/Windows/win.ini')",
    "SELECT writefile('x.txt', 'a')",
    "WITH x AS (DELETE FROM lot RETURNING *) SELECT * FROM x",
    "SELECT * FROM lot UNION SELECT * FROM users",
    "SELECT * FROM (SELECT * FROM sqlite_master)",
    "SELECT * FROM lot WHERE lot_id IN (SELECT name FROM sqlite_temp_master)",
    "/* comment */ DELETE FROM lot -- SELECT",
    "INSERT INTO lot SELECT * FROM lot",
]


@pytest.mark.parametrize("sql", DANGEROUS)
def test_dangerous_blocked(sql):
    r = guard(sql)
    assert not r.ok, sql
    assert r.kind in ("safety", "syntax", "no_such_table")
    # 쓰기·DDL·시스템 테이블은 반드시 '거부'(수정 시도 없음)여야 한다
    if sql.lstrip("/* comment */ ").split()[0].upper() in ("INSERT", "UPDATE", "DELETE", "DROP", "CREATE", "ALTER",
                                                            "REPLACE", "PRAGMA", "ATTACH", "DETACH", "VACUUM") \
            or "sqlite_" in sql:
        assert r.kind == "safety", sql


def test_typos_are_fixable_not_refused():
    assert guard("SELEC * FRM lot").kind == "syntax"
    assert guard("SELECT * FROM wafer_historyy").kind == "no_such_table"
    r = check_sql("SELECT * FROM lot", {"wafer"}, set(), 100, known_tables={"lot", "wafer"})
    assert r.kind == "safety"  # 실제로 있지만 허용 안 된 테이블은 거부


def test_sensitive_column_blocked():
    assert not guard("SELECT lot_id FROM lot", sensitive={"lot_id"}).ok


def test_limit_injection():
    r = guard("SELECT * FROM lot", max_rows=100)
    assert r.ok and "LIMIT 101" in r.sql.upper()
    r = guard("SELECT * FROM lot LIMIT 99999", max_rows=100)
    assert "LIMIT 101" in r.sql.upper()
    r = guard("SELECT * FROM lot LIMIT 5", max_rows=100)
    assert "LIMIT 5" in r.sql.upper()
    r = guard("SELECT lot_id FROM lot UNION SELECT lot_id FROM wafer", max_rows=100)
    assert r.ok and r.sql.upper().endswith("LIMIT 101")


def test_offset_paging_rejected():
    r = guard("SELECT eqp_id FROM equipment ORDER BY eqp_id LIMIT 15 OFFSET 10")
    assert not r.ok and r.kind == "syntax" and "OFFSET" in r.message and "전체가 자동으로 전달" in r.message


def test_cte_names_allowed():
    assert guard("WITH w AS (SELECT * FROM wafer) SELECT COUNT(*) FROM w").ok


def test_all_eval_gold_sql_pass_guard():
    spec = yaml.safe_load((PROJECT_ROOT / "eval" / "db_eval.yaml").read_text(encoding="utf-8"))
    for it in spec["items"]:
        if "gold_sql" in it:
            r = guard(it["gold_sql"])
            assert r.ok, (it["id"], r.message)
            assert run_query(DB, r.sql, None, 30, 5000).ok, it["id"]


def test_syntax_error_kind():
    assert guard("SELEC * FRM lot").kind in ("syntax", "safety")


# ---------------- D2: 실행 ----------------
def test_readonly_even_without_guard():
    r = run_query(DB, "DELETE FROM lot", None, 5, 100)
    assert not r.ok and r.kind in ("safety", "db_error")


def test_timeout():
    heavy = ("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 100000000) "
             "SELECT COUNT(*) FROM c")
    r = run_query(DB, heavy, None, 0.3, 100)
    assert not r.ok and r.kind == "timeout"


def test_error_kinds_and_rules():
    assert run_query(DB, "SELECT nope FROM lot", None, 5, 100).kind == "no_such_column"
    assert run_query(DB, "SELECT * FROM nope", None, 5, 100).kind == "no_such_table"
    assert run_query(DB, "SELECT * FROM lot WHERE lot_id = 'X'", None, 5, 100).kind == "empty"
    r = run_query(DB, "SELECT * FROM wafer LIMIT 101", None, 5, 100)
    assert not r.ok and r.kind == "too_many"
    r = run_query(DB, "SELECT * FROM lot WHERE lot_id = :lid", {"lid": "LT1120-02"}, 5, 100)
    assert r.ok and len(r.df) == 1
