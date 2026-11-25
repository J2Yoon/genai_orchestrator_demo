"""G2: 사실 수집(가짜 DB — 응답 표는 실제 fab.db에서) + 센서 헤더 + 정적 검사. LLM 없음."""
import json
import sqlite3

import pandas as pd
import pytest

from agents.codegen_agent import facts as fx
from agents.codegen_agent import state as st
from agents.codegen_agent.checks import check
from agents.codegen_agent.headergen import chamber_const, const_name, render
from contracts import store
from contracts.analysis_schema import AnalysisRecord
from contracts.config import get_settings
from contracts.schemas import AgentResponse, Artifact
from tests.codegen_agent.golden import SLOTS

DB = get_settings().fab_db_path


def q(sql: str) -> pd.DataFrame:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        return pd.read_sql_query(sql, con)
    finally:
        con.close()


def inline(df: pd.DataFrame) -> AgentResponse:
    return AgentResponse.ok("[조건] x\n```csv\n" + df.to_csv(index=False) + "```")


class FakeDB:
    """지시문 키워드로 실제 DB 결과를 돌려주는 가짜 DB agent."""

    def __init__(self):
        self.tasks = []

    def __call__(self, target, task, input_refs=None, **kw):
        self.tasks.append(task)
        if "equipment" in task:
            return inline(q("SELECT eqp_id, chamber, eqp_type, step_id FROM equipment"))
        if "센서 메타" in task:
            step = task.split("공정 ")[1].split("의")[0]
            return inline(q(f"""SELECT s.sensor_id, s.unit, r.target, r.lsl, r.usl FROM sensor s
                               JOIN recipe_spec r ON r.sensor_id = s.sensor_id
                               JOIN process_step p ON p.step_id = r.step_id AND p.eqp_type = s.eqp_type
                               WHERE r.step_id = '{step}'"""))
        if "웨이퍼별 FDC" in task:
            df = q("""SELECT f.wafer_id, f.mean_val, f.max_val, f.std_val, h.track_in, l.product_id, y.yield_pct
                      FROM fdc_summary f JOIN wafer_history h ON h.wafer_id=f.wafer_id AND h.step_id=f.step_id
                      JOIN wafer w ON w.wafer_id=f.wafer_id JOIN lot l ON l.lot_id=w.lot_id
                      JOIN wafer_yield y ON y.wafer_id=f.wafer_id
                      WHERE f.eqp_id='ETCH-02' AND f.chamber='CH-B' AND f.sensor_id='RF_REFL_PWR' ORDER BY h.track_in""")
            rid = store.save_result("tr-fx", df)
            return AgentResponse.ok("[조건] 558행", artifacts=[Artifact(kind="result", id=rid, summary="s")])
        return AgentResponse.fail("모름", kind="missing_info", missing=["대상"])


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()
    monkeypatch.setattr(fx, "call_agent", fake)
    with st.codegen_state("tr-fx"):
        yield fake


# ---------------- 사실 수집 ----------------
def test_equipment_and_candidates(db):
    def fresh(*args):  # 요청마다 DB 호출 수가 새로 세어지므로, 경우마다 새 요청으로
        with st.codegen_state("tr-fx-eq"):
            return fx.equipment(*args)

    assert fresh("ETCH-02", "CH-B") == ("CH-B", "ETCH_GATE", "ETCH", ["CH-A", "CH-B"])
    with pytest.raises(fx.FactsError) as e:
        fresh("ETCH-09", "CH-B")
    assert e.value.kind == "missing_info" and "ETCH-02" in e.value.message
    with pytest.raises(fx.FactsError) as e:
        fresh("ETCH-02", None)  # 챔버가 2개 → 지정 요청
    assert "CH-A, CH-B" in e.value.message
    assert fresh("CMP-01", None)[0] == "CH-A"  # 단일 챔버는 자동


@pytest.mark.parametrize("term,expected", [
    ("RF_REFL_PWR", "RF_REFL_PWR"), ("rf_refl_pwr", "RF_REFL_PWR"), ("반사전력", "RF_REFL_PWR"),
    ("RF 반사", "RF_REFL_PWR"), ("ESC 온도", "ESC_TEMP"),
])
def test_resolve_sensor(db, term, expected):
    metas = fx.sensor_meta("ETCH_GATE", "ETCH")
    assert fx.resolve_sensor(term, metas).sensor_id == expected


def test_unknown_sensor_gives_real_candidates(db):
    metas = fx.sensor_meta("ETCH_GATE", "ETCH")
    with pytest.raises(fx.FactsError) as e:
        fx.resolve_sensor("RF_MAGIC", metas)
    assert e.value.kind == "missing_info" and "RF_REFL_PWR" in e.value.message and e.value.missing == ["센서"]
    cmp_metas = fx.sensor_meta("CMP_ILD", "CMP")
    assert fx.resolve_sensor("패드 온도", cmp_metas).sensor_id == "PAD_TEMP"


def test_sensor_meta_values(db):
    m = {s.sensor_id: s for s in fx.sensor_meta("ETCH_GATE", "ETCH")}
    assert set(m) == {"RF_FWD_PWR", "RF_REFL_PWR", "CHAMBER_PRESS", "ESC_TEMP", "CF4_FLOW"}
    assert (m["RF_REFL_PWR"].unit, m["RF_REFL_PWR"].usl) == ("W", 30.0)


def test_from_analysis():
    raw = json.loads((get_settings().mock_data_dir / "mock_responses" / "tr-demo-a1.json").read_text(encoding="utf-8"))
    store.save_analysis(AnalysisRecord.model_validate(raw))
    rc, th, sensor = fx.from_analysis("tr-demo-a1", None)
    assert rc["chamber"] == "CH-B" and sensor == "RF_REFL_PWR"
    assert (th.warn, th.hold, th.window, th.min_hits, th.source) == (14.0, 16.0, 3, 2, "analysis:tr-demo-a1")
    with pytest.raises(fx.FactsError) as e:
        fx.from_analysis("tr-none-a000000", None)
    assert e.value.kind == "missing_info"


def test_replay_data_and_labels(db):
    f = fx.Facts("fdc_interlock", "ETCH-02", "CH-B", "ETCH_GATE", "ETCH",
                 sensors=[fx.SensorMeta("ETCH", "RF_REFL_PWR", "W", 10, 0, 30)])
    fdc, labels = fx.replay_data(f)
    assert len(fdc) == 558 and fdc["track_in"].is_monotonic_increasing
    assert set(fdc["sensor_id"]) == {"RF_REFL_PWR"} and labels["is_bad"].sum() == 165  # G1 정답 경로와 같은 라벨


def test_db_call_limit(db, monkeypatch):
    monkeypatch.setenv("CODEGEN_DB_CALL_LIMIT", "1")
    fx.equipment("ETCH-02", "CH-B")
    with pytest.raises(fx.FactsError, match="상한"):
        fx.sensor_meta("ETCH_GATE", "ETCH")


# ---------------- 센서 헤더 ----------------
def test_header_constants():
    assert const_name("RF_REFL_PWR") == "kRfReflPwr" and chamber_const("ETCH-02", "CH-B") == "kEtch02_ChB"
    h = render([fx.SensorMeta("ETCH", "RF_REFL_PWR", "W", 10, 0, 30)], [("ETCH-02", "CH-B")], "test")
    assert 'kRfReflPwr{"ETCH", "RF_REFL_PWR", "W", 10.0, 0.0, 30.0}' in h and 'kEtch02_ChB{"ETCH-02", "CH-B"}' in h


# ---------------- 정적 검사 ----------------
NAMES = {"ETCH-02", "CH-A", "CH-B", "ETCH_GATE", "ETCH", "RF_REFL_PWR", "RF_FWD_PWR"}
FIXED = {k: SLOTS[k] for k in ("EQP_ID", "CHAMBER", "SENSOR_ID", "STEP_ID", "WARN", "HOLD", "ANALYSIS_ID")}


def run_check(**override):
    slots = dict(SLOTS, **override)
    return check(slots, {"src/m.cpp": slots["EVALUATE_BODY"]}, NAMES, FIXED)


def test_golden_slots_pass():
    r = run_check()
    assert r.ok, r.text()


@pytest.mark.parametrize("body,rule", [
    ('system("rm -rf /"); return Verdict::kOk;', "NO_SHELL"),
    ("popen(\"ls\", \"r\"); return Verdict::kOk;", "NO_SHELL"),
    ("int fd = socket(2, 1, 0); return Verdict::kOk;", "NO_SOCKET"),
    ('std::ofstream f("x.txt"); return Verdict::kOk;', "NO_FILE_WRITE"),
    ('FILE* f = fopen("x", "w"); return Verdict::kOk;', "NO_FILE_WRITE"),
    ("auto* p = new int(1); return Verdict::kOk;", "NO_RAW_NEW_DELETE"),
    ("SetHoldOnEquipment(); return Verdict::kHold;", "NO_EQUIPMENT_WRITE"),
    ("SendS2F41(); return Verdict::kHold;", "NO_EQUIPMENT_WRITE"),
    ("while (true) {} ", "NO_INFINITE_LOOP"),
    ("for (;;) {}", "NO_INFINITE_LOOP"),
    ('if (s.sensor_id == "RF_REFL_PWR") return Verdict::kWarn; return Verdict::kOk;', "NO_HARDCODED_NAME_IN_LOGIC"),
    ('if (s.eqp_id == "ETCH-02") return Verdict::kWarn; return Verdict::kOk;', "NO_HARDCODED_NAME_IN_LOGIC"),
    ("if (s.mean_val >= 16.0) return Verdict::kHold; return Verdict::kOk;", "NO_THRESHOLD_LITERAL_IN_LOGIC"),
    ("if (s.mean_val >= 14) return Verdict::kWarn; return Verdict::kOk;", "NO_THRESHOLD_LITERAL_IN_LOGIC"),
])
def test_forbidden_patterns(body, rule):
    r = run_check(EVALUATE_BODY=body)
    assert not r.ok and any(rule in p for p in r.problems), r.text()


def test_zero_and_one_decimals_allowed():  # B27: cfg_.warn < 0.0 검증이 '임계치 하드코딩'으로 막히던 문제
    ok = run_check(CTOR_VALIDATION="if (cfg_.warn < 0.0 || cfg_.window < 1) { throw std::invalid_argument(\"x\"); }")
    assert ok.ok, ok.text()
    assert not run_check(CTOR_VALIDATION="if (cfg_.warn < 2.5) { throw std::invalid_argument(\"x\"); }").ok


def test_array_size_and_test_placeholder_allowed():  # B30
    body = "static const std::array<double, 5> v{}; double b[5]{}; (void)b; return v.size() ? Verdict::kOk : Verdict::kSkip;"
    assert run_check(EVALUATE_BODY=body).ok, run_check(EVALUATE_BODY=body).text()
    assert not run_check(EVALUATE_BODY="if (s.mean_val > 5) return Verdict::kWarn; return Verdict::kOk;").ok
    assert run_check(TEST_CASES='TEST(X, Y) { make("ETCH-02", "CH-B", "UNKNOWN_SENSOR", 1.0); }').ok


def test_allowed_small_literals_and_comments():
    body = "// 임계치 16.0은 cfg_.hold로 온다\nconst double v = s.mean_val * 1;\nreturn v >= cfg_.hold ? Verdict::kHold : Verdict::kOk;"
    assert run_check(EVALUATE_BODY=body).ok


def test_unknown_name_in_tests():
    r = run_check(TEST_CASES=SLOTS["TEST_CASES"].replace('"CH-A"', '"CH-Z"'))
    assert not r.ok and any("UNKNOWN_NAME" in p and "CH-Z" in p for p in r.problems)
    r = run_check(TEST_CASES='TEST(X, Y) { make("ETCH-02", "CH-B", "RF_MAGIC_PWR", 1.0); }')
    assert any("RF_MAGIC_PWR" in p for p in r.problems)


def test_fixed_values_cannot_change():
    r = run_check(HOLD="18.0")
    assert not r.ok and any("FIXED_VALUE" in p and "HOLD" in p for p in r.problems)
