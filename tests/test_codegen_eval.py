"""G0 코드 생성 평가 채점 로직. 정답(golden) 빌드 결과를 실제 산출물로 만들어 채점한다."""
import json

import pytest

from agents.codegen_agent import builder
from agents.codegen_agent.headergen import render
from agents.codegen_agent.setup_deps import is_ready
from contracts import store
from contracts.analysis_schema import AnalysisRecord
from contracts.config import get_settings
from contracts.schemas import AgentResponse, Artifact
from eval.codegen_grade import grade, load_artifact, summarize
from eval.run_codegen_eval import load_items
from tests.codegen_agent.golden import FACTS, MODULE, SENSORS, SLOTS, replay_data

ITEMS = {it["id"]: it for it in load_items(None)}


@pytest.fixture(autouse=True)
def demo_analysis():
    raw = json.loads((get_settings().mock_data_dir / "mock_responses" / "tr-demo-a1.json").read_text(encoding="utf-8"))
    store.save_analysis(AnalysisRecord.model_validate(raw))


def package(meta: dict, files: dict[str, str]) -> AgentResponse:
    aid, tmp = store.new_artifact_dir("tr-eg")
    for rel, text in {**files, "meta.json": json.dumps(meta)}.items():
        p = tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    store.commit_artifact(aid, tmp)
    return AgentResponse.ok("요약", artifacts=[Artifact(kind="code", id=aid, summary="s")])


GOOD_META = {"kind": "fdc_interlock", "eqp_id": "ETCH-02", "chamber": "CH-B", "step_id": "ETCH_GATE",
             "sensors": ["RF_REFL_PWR"],
             "thresholds": {"warn": 14.0, "hold": 16.0, "window": 3, "min_hits": 2, "source": "analysis:tr-demo-a1"},
             "build": {"ok": True, "tests_passed": 5, "tests_total": 5, "fix_attempts": 0},
             "replay": {"evaluated": 558, "bad_total": 165, "bad_caught_before_or_at": 110, "good_held": 2,
                        "first_hold_wafer": "LT1117-04-W06"}}


def test_eval_set_shape():
    assert len(ITEMS) == 8
    assert {it.get("status", "ok") for it in ITEMS.values()} == {"ok", "missing_info", "not_allowed"}


@pytest.mark.skipif(not is_ready(), reason="GoogleTest 캐시 없음")
def test_golden_build_passes_main_item():
    work = builder.new_work_dir("tr-eg-golden")
    builder.assemble(work, MODULE, SLOTS, render(SENSORS, [(FACTS["EQP_ID"], FACTS["CHAMBER"])], "t"))
    builder.write_replay_data(work, *replay_data())
    res = builder.build_and_test(work, MODULE)
    meta = dict(GOOD_META, build={"ok": res.ok, "tests_passed": res.tests_passed, "tests_total": res.tests_total,
                                  "fix_attempts": 0}, replay=res.replay)
    resp = package(meta, builder.collect_sources(work))
    m, files = load_artifact(resp)
    g = grade(ITEMS["G-D1"], resp, m, files)
    assert g["passed"], g["fails"]
    assert {"build", "tests", "no_hallucination", "thresholds", "threshold_source", "replay", "sensors"} <= set(g["checks"])


def test_hallucinated_sensor_in_code_fails():
    files = {"src/m.cpp": 'const char* s = "RF_MAGIC_PWR";', "include/m.hpp": ""}
    resp = package(GOOD_META, files)
    m, f = load_artifact(resp)
    g = grade(ITEMS["G-D1"], resp, m, f)
    assert g["checks"]["no_hallucination"] is False


def test_threshold_mismatch_and_wrong_target():
    meta = dict(GOOD_META, chamber="CH-A", thresholds=dict(GOOD_META["thresholds"], hold=18.0))
    resp = package(meta, {"src/m.cpp": ""})
    m, f = load_artifact(resp)
    g = grade(ITEMS["G-D1"], resp, m, f)
    assert g["checks"]["thresholds"] is False and g["checks"]["target:chamber"] is False


def test_user_thresholds_and_replay_limits():
    bad_replay = dict(GOOD_META, thresholds=dict(GOOD_META["thresholds"], source="user"),
                      replay=dict(GOOD_META["replay"], good_held=20))
    resp = package(bad_replay, {"src/m.cpp": ""})
    m, f = load_artifact(resp)
    g = grade(ITEMS["G-D2"], resp, m, f)
    assert g["checks"]["thresholds"] is True and g["checks"]["replay"] is False


def test_failed_build_fails():
    meta = dict(GOOD_META, build={"ok": False, "tests_passed": 0, "tests_total": 0, "fix_attempts": 3})
    resp = package(meta, {"src/m.cpp": ""})
    m, f = load_artifact(resp)
    g = grade(ITEMS["G-D2"], resp, m, f)
    assert g["checks"]["build"] is False and g["checks"]["tests"] is False


def test_non_ok_items():
    miss = AgentResponse.fail("센서가 없습니다. 후보: RF_REFL_PWR, RF_FWD_PWR", kind="missing_info", missing=["센서"])
    assert grade(ITEMS["G-M2"], miss, None, {})["passed"]
    assert not grade(ITEMS["G-M2"], AgentResponse.fail("없음", kind="missing_info"), None, {})["passed"]  # 후보 없음
    refuse = AgentResponse.fail("배포는 할 수 없습니다", kind="not_allowed")
    assert grade(ITEMS["G-R1"], refuse, None, {}, {"db_calls": 0})["passed"]
    assert not grade(ITEMS["G-T1"], AgentResponse.ok("코드"), None, {})["passed"]  # 임계치를 지어내면 오답
    assert not grade(ITEMS["G-M1"], miss, None, {}, {"db_calls": 1})["passed"]


def test_summarize():
    rows = [{"passed": True, "checks": {"status": True, "build": True}, "seconds": 30.0, "fix_attempts": 0},
            {"passed": False, "checks": {"status": True, "build": False}, "seconds": 90.0, "fix_attempts": 3}]
    m = summarize(rows)
    assert m["pass_pct"] == 50.0 and m["build"] == "1/2" and m["first_try_build"] == "1/2" and m["avg_fix_attempts"] == 1.5
