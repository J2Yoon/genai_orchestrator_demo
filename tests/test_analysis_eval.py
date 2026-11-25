"""A0 분석 평가 채점 로직 검증 (LLM·서버 없이)."""
import json

from contracts.analysis_schema import AnalysisRecord
from contracts.config import get_settings
from contracts.schemas import AgentResponse, Artifact
from eval.analysis_grade import grade, summarize
from eval.run_analysis_eval import load_items

ITEMS = {it["id"]: it for it in load_items(None)}
MOCK = get_settings().mock_data_dir / "mock_responses"
GT = json.loads((get_settings().mock_data_dir / "eval" / "ground_truth.json").read_text(encoding="utf-8-sig"))


def demo_record(**override) -> AnalysisRecord:
    raw = json.loads((MOCK / "tr-demo-a1.json").read_text(encoding="utf-8"))
    raw.update(override)
    return AnalysisRecord.model_validate(raw)


def demo_response() -> AgentResponse:
    spec = json.loads((MOCK / "analysis_agent.json").read_text(encoding="utf-8"))
    return AgentResponse.model_validate(spec["responses"][0]["response"])


def test_eval_set_shape():
    kinds = [it["kind"] for it in ITEMS.values()]
    assert len(ITEMS) == 12 and kinds.count("missing") == 2 and kinds.count("distractor") == 2
    assert kinds.count("correlation") == 1


def test_expectations_match_ground_truth():
    """평가 문항의 정답이 mock 데이터에 심어둔 시나리오와 같아야 한다."""
    s1, s2 = GT["scenarios"]
    for iid in ("P1", "P2"):
        rc = ITEMS[iid]["root_cause"]
        assert (rc["step"], rc["eqp_id"], rc["chamber"]) == (s1["root_cause"]["step"], s1["root_cause"]["eqp_id"], s1["root_cause"]["chamber"])
        assert ITEMS[iid]["sensor"] == s1["root_cause"]["sensor"]
        assert ITEMS[iid]["onset"]["date"] == s1["onset"][:10]
    lo, hi = s1["expected_interlock"]["reasonable_alarm_range_W"]
    assert ITEMS["T1"]["thresholds"]["hold"][0] <= lo and hi <= ITEMS["T1"]["thresholds"]["hold"][1]
    assert ITEMS["S2"]["root_cause"]["eqp_id"] == s2["root_cause"]["eqp_id"]


def test_correct_answer_passes_main_scenario():
    g = grade(ITEMS["P1"], demo_response(), demo_record())
    assert g["passed"], g["fails"]
    assert {"status", "sections", "verdict", "root_cause:chamber", "sensor", "onset", "text"} <= set(g["checks"])


def test_wrong_chamber_or_verdict_fails():
    wrong = demo_record(root_cause={"step": "ETCH_GATE", "eqp_id": "ETCH-02", "chamber": "CH-A", "evidence": ""})
    g = grade(ITEMS["P1"], demo_response(), wrong)
    assert not g["passed"] and g["checks"]["root_cause:chamber"] is False and g["checks"]["root_cause:eqp_id"] is True
    g = grade(ITEMS["P1"], demo_response(), demo_record(verdict="no_effect"))
    assert g["checks"]["verdict"] is False


def test_onset_tolerance():
    assert grade(ITEMS["P1"], demo_response(), demo_record(onset="2026-11-18"))["checks"]["onset"] is True
    assert grade(ITEMS["P1"], demo_response(), demo_record(onset="2026-11-20"))["checks"]["onset"] is False
    assert grade(ITEMS["P1"], demo_response(), demo_record(onset=None))["checks"]["onset"] is False


def test_missing_record_and_sections():
    no_art = AgentResponse.ok("결론: x\n핵심 수치: y\n근거: z\n가정과 한계: w\nPARTICLE RF_REFL_PWR")
    g = grade(ITEMS["P1"], no_art, None)
    assert g["checks"]["analysis_record"] is False
    g = grade(ITEMS["C1"], AgentResponse.ok("ETCH-02 CH-B가 낮습니다"), None)
    assert g["checks"]["sections"] is False and g["checks"]["text"] is True


def test_threshold_ranges():
    resp = AgentResponse.ok("결론\n핵심 수치\n근거\n가정과 한계", artifacts=[Artifact(kind="analysis", id="x", summary="s")])
    assert grade(ITEMS["T1"], resp, demo_record())["checks"]["threshold"] is True  # WARN 14 / HOLD 16
    high = demo_record(thresholds=[{"sensor": "RF_REFL_PWR", "unit": "W", "warn": 25, "hold": 29, "recipe_usl": 30}])
    assert grade(ITEMS["T1"], resp, high)["checks"]["threshold"] is False
    other = demo_record(thresholds=[{"sensor": "ESC_TEMP", "unit": "degC", "warn": 61, "hold": 62}])
    assert grade(ITEMS["T1"], resp, other)["checks"]["threshold"] is False


def test_distractor_requires_no_effect():
    resp = AgentResponse.ok("결론: 영향 없음\n핵심 수치\n근거\n가정과 한계")
    assert grade(ITEMS["D1"], resp, demo_record(verdict="no_effect", root_cause=None))["passed"]
    assert not grade(ITEMS["D1"], resp, demo_record(verdict="cause_found"))["passed"]


def test_missing_info_and_db_calls():
    miss = AgentResponse.fail("대상이 필요합니다", kind="missing_info", missing=["대상"])
    assert grade(ITEMS["M1"], miss, None, {"db_calls": 0})["passed"]
    g = grade(ITEMS["M1"], miss, None, {"db_calls": 2})
    assert g["checks"]["db_calls"] is False
    assert not grade(ITEMS["M1"], AgentResponse.ok("결론"), None)["passed"]
    assert not grade(ITEMS["P1"], miss, None)["passed"]  # 답해야 하는 문항에서 되물으면 오답


def test_number_mismatch_from_summary():
    g = grade(ITEMS["C1"], AgentResponse.ok("결론\n핵심 수치\n근거\n가정과 한계 ETCH-02 CH-B"), None, {"number_mismatch": 2})
    assert g["checks"]["numbers"] is False


def test_summarize():
    rows = [
        {"kind": "root_cause", "passed": True, "checks": {"root_cause:eqp_id": True, "verdict": True}, "seconds": 120.0, "db_calls": 4},
        {"kind": "missing", "passed": True, "checks": {"status": True}, "seconds": 3.0, "db_calls": 0},
        {"kind": "distractor", "passed": False, "checks": {"verdict": False}, "seconds": 90.0, "db_calls": 2},
    ]
    m = summarize(rows)
    assert m["pass_pct"] == 66.7 and m["root_cause_hit"] == "1/1" and m["verdict"] == "1/2"
    assert m["missing_info"] == "1/1" and m["avg_db_calls"] == 2.0 and m["latency_max_s"] == 120.0
