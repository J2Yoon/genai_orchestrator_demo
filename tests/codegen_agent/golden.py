"""G1 정답 빈칸 (사람이 쓴 것). LLM 없이 템플릿 → 빌드 → 테스트 → 재생 경로를 검증하는 기준.
실제 생성에서는 LLM이 같은 빈칸을 채운다(generator.py)."""
import sqlite3

import pandas as pd

from agents.codegen_agent.headergen import SensorMeta
from contracts.config import get_settings

MODULE = "fdc_interlock"
FACTS = dict(EQP_ID="ETCH-02", CHAMBER="CH-B", SENSOR_ID="RF_REFL_PWR", STEP_ID="ETCH_GATE",
             WARN="14.0", HOLD="16.0", ANALYSIS_ID="tr-demo-a1")

SLOTS = {
    **FACTS,
    "CLASS_NAME": "FdcInterlock",
    "PURPOSE": "ETCH-02 CH-B RF 반사전력 드리프트 조기 차단",
    "CLASS_DOC": "웨이퍼 단위 센서 요약값(mean)을 WARN/HOLD로 판정한다. HOLD는 최근 window장 중 min_hits장 초과일 때.",
    "EXTRA_CONFIG": "",
    "EXTRA_MEMBERS": "",
    "CTOR_VALIDATION": (
        "if (cfg_.eqp_id.empty() || cfg_.chamber.empty() || cfg_.sensor_id.empty()) {\n"
        "        throw std::invalid_argument(\"target must be set\");\n"
        "    }"),
    "EVALUATE_BODY": (
        "const double v = s.mean_val;\n"
        "    if (judge_.push(v >= cfg_.hold)) {\n"
        "        return Verdict::kHold;\n"
        "    }\n"
        "    if (v >= cfg_.warn) {\n"
        "        return Verdict::kWarn;\n"
        "    }\n"
        "    return Verdict::kOk;"),
    "TEST_CASES": """TEST(FdcInterlock, NormalIsOk) {
    fab::FdcInterlock il(base_config());
    EXPECT_EQ(il.evaluate(make("ETCH-02", "CH-B", "RF_REFL_PWR", 10.0)), fab::Verdict::kOk);
}

TEST(FdcInterlock, WarnAtBoundary) {
    fab::FdcInterlock il(base_config());
    EXPECT_EQ(il.evaluate(make("ETCH-02", "CH-B", "RF_REFL_PWR", 14.0)), fab::Verdict::kWarn);
}

TEST(FdcInterlock, HoldNeedsTwoOfThree) {
    fab::FdcInterlock il(base_config());
    EXPECT_EQ(il.evaluate(make("ETCH-02", "CH-B", "RF_REFL_PWR", 17.0)), fab::Verdict::kWarn);
    EXPECT_EQ(il.evaluate(make("ETCH-02", "CH-B", "RF_REFL_PWR", 17.5)), fab::Verdict::kHold);
}

TEST(FdcInterlock, OtherTargetIsSkipped) {
    fab::FdcInterlock il(base_config());
    EXPECT_EQ(il.evaluate(make("ETCH-02", "CH-A", "RF_REFL_PWR", 30.0)), fab::Verdict::kSkip);
}

TEST(FdcInterlock, InvalidConfigThrows) {
    auto c = base_config();
    c.warn = 20.0;
    c.hold = 10.0;
    EXPECT_THROW(fab::FdcInterlock il(c), std::invalid_argument);
}""",
}

SENSORS = [SensorMeta("ETCH", "RF_REFL_PWR", "W", 10, 0, 30), SensorMeta("ETCH", "RF_FWD_PWR", "W", 800, 760, 840)]


def replay_data() -> tuple[pd.DataFrame, pd.DataFrame]:
    """실제 DB에서: ETCH-02 CH-B 웨이퍼의 RF_REFL_PWR (track_in 순) + 불량 라벨(제품 기준선 -5%p 이하)."""
    con = sqlite3.connect(f"file:{get_settings().fab_db_path}?mode=ro", uri=True)
    fdc = pd.read_sql_query(
        """SELECT f.wafer_id, f.step_id, f.eqp_id, f.chamber, f.sensor_id, f.mean_val, f.max_val, f.std_val
           FROM fdc_summary f JOIN wafer_history h ON h.wafer_id = f.wafer_id AND h.step_id = f.step_id
           WHERE f.eqp_id = 'ETCH-02' AND f.chamber = 'CH-B' AND f.sensor_id = 'RF_REFL_PWR'
           ORDER BY h.track_in""", con)
    labels = pd.read_sql_query(
        """SELECT y.wafer_id, CASE WHEN y.yield_pct <= (CASE l.product_id WHEN 'D1X-8G' THEN 91.5 ELSE 89.0 END) - 5
                                  THEN 1 ELSE 0 END AS is_bad
           FROM wafer_yield y JOIN wafer w ON w.wafer_id = y.wafer_id JOIN lot l ON l.lot_id = w.lot_id""", con)
    con.close()
    return fdc, labels
