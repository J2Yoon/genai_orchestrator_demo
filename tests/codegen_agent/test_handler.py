"""G3: 고정 워크플로 전체 경로 — 가짜 LLM(정해진 해석·빈칸) + 가짜 DB(실제 fab.db 결과) + 실제 g++ 빌드."""
import json

import pytest

from agents.codegen_agent import facts as fx
from agents.codegen_agent import generator
from agents.codegen_agent.handler import handle
from agents.codegen_agent.parser import CodeRequest
from agents.codegen_agent.setup_deps import is_ready
from contracts import store
from contracts.analysis_schema import AnalysisRecord
from contracts.config import get_settings
from contracts.schemas import AgentRequest
from eval.codegen_grade import grade, load_artifact
from eval.run_codegen_eval import load_items
from tests.codegen_agent.golden import SLOTS
from tests.codegen_agent.test_facts_checks import FakeDB

ITEMS = {it["id"]: it for it in load_items(None)}
GOOD_LOGIC = generator.LogicSlots(
    class_doc=SLOTS["CLASS_DOC"], ctor_validation=SLOTS["CTOR_VALIDATION"], evaluate_body=SLOTS["EVALUATE_BODY"],
    extra_config="", extra_members="", test_cases=SLOTS["TEST_CASES"])


class FakeStructured:
    """with_structured_output(...).invoke()가 정해진 객체들을 차례로 돌려준다."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = 0

    def with_structured_output(self, *a, **k):
        return self

    def invoke(self, _messages):
        self.calls += 1
        r = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        return {"parsed": r, "raw": None, "parsing_error": None}


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()
    monkeypatch.setattr(fx, "call_agent", fake)
    raw = json.loads((get_settings().mock_data_dir / "mock_responses" / "tr-demo-a1.json").read_text(encoding="utf-8"))
    store.save_analysis(AnalysisRecord.model_validate(raw))
    return fake


def req(task="t", refs=None, tid="tr-cg"):
    return AgentRequest(task=task, trace_id=tid, depth=1, input_refs=refs or [])


def parsed(**kw):
    base = dict(request_type="generate", kind="fdc_interlock", use_analysis=False)
    base.update(kw)
    return CodeRequest(**base)


needs_build = pytest.mark.skipif(not is_ready(), reason="GoogleTest 캐시 없음")


@needs_build
def test_interlock_from_analysis_end_to_end(db):
    r = handle(req(refs=["tr-demo-a1"], tid="tr-cg-d1"),
               parser_model=FakeStructured(parsed(sensors=["반사전력"], use_analysis=True)),
               generator_model=FakeStructured(GOOD_LOGIC))
    assert r.status == "ok", r.error
    meta, files = load_artifact(r)
    g = grade(ITEMS["G-D1"], r, meta, files)
    assert g["passed"], g["fails"]
    assert "임계치와 출처: WARN 14.0 / HOLD 16.0" in r.result and "analysis:tr-demo-a1" in r.result
    assert "단위 테스트: 5/5" in r.result and "사전 차단 가능" in r.result
    assert len(db.tasks) == 3  # 설비 + 센서 메타 + 재생 데이터


@needs_build
def test_compile_error_then_fixed(db):
    broken = GOOD_LOGIC.model_copy(update={"evaluate_body": "return Verdict::kOk  // 세미콜론 없음"})
    gen = FakeStructured(broken, GOOD_LOGIC)
    r = handle(req(tid="tr-cg-fix"), parser_model=FakeStructured(parsed(eqp_id="ETCH-02", chamber="CH-B", sensors=["RF_REFL_PWR"],
                                                                         warn=14.0, hold=16.0, window=3, min_hits=2)),
               generator_model=gen)
    assert r.status == "ok" and gen.calls == 2 and "수정 1회 후" in r.result
    meta, _ = load_artifact(r)
    assert meta["build"]["fix_attempts"] == 1 and meta["thresholds"]["source"] == "user"


@needs_build
def test_static_check_failure_goes_back_to_llm(db):
    literal = GOOD_LOGIC.model_copy(update={"evaluate_body": "return s.mean_val >= 16.0 ? Verdict::kHold : Verdict::kOk;"})
    gen = FakeStructured(literal, GOOD_LOGIC)
    r = handle(req(tid="tr-cg-chk"), parser_model=FakeStructured(parsed(eqp_id="ETCH-02", chamber="CH-B", sensors=["RF_REFL_PWR"],
                                                                         warn=14.0, hold=16.0)),
               generator_model=gen)
    assert r.status == "ok" and gen.calls == 2


@needs_build
def test_gives_up_after_max_fix(db, monkeypatch):
    monkeypatch.setenv("CODEGEN_MAX_FIX", "1")
    broken = GOOD_LOGIC.model_copy(update={"evaluate_body": "return Verdict::kOk"})
    r = handle(req(tid="tr-cg-giveup"), parser_model=FakeStructured(parsed(eqp_id="ETCH-02", chamber="CH-B", sensors=["RF_REFL_PWR"],
                                                                            warn=14.0, hold=16.0)),
               generator_model=FakeStructured(broken))
    assert r.status == "error" and r.error_kind == "system" and "검증을 통과하지 못했습니다" in r.error


def test_deploy_is_refused_without_db(db):
    r = handle(req(), parser_model=FakeStructured(parsed(request_type="deploy")), generator_model=FakeStructured(GOOD_LOGIC))
    assert r.error_kind == "not_allowed" and db.tasks == []


def test_missing_target_without_db(db):
    r = handle(req(), parser_model=FakeStructured(parsed(missing=["대상 설비"])), generator_model=FakeStructured(GOOD_LOGIC))
    assert r.error_kind == "missing_info" and db.tasks == []


def test_unknown_sensor_gives_candidates(db):
    r = handle(req(), parser_model=FakeStructured(parsed(eqp_id="ETCH-02", chamber="CH-B", sensors=["RF_MAGIC"], hold=20.0)),
               generator_model=FakeStructured(GOOD_LOGIC))
    assert r.error_kind == "missing_info" and "RF_REFL_PWR" in r.error


def test_no_threshold_is_not_invented(db):
    r = handle(req(), parser_model=FakeStructured(parsed(eqp_id="ETCH-02", chamber="CH-B", sensors=["반사전력"])),
               generator_model=FakeStructured(GOOD_LOGIC))
    assert r.error_kind == "missing_info" and r.missing == ["임계치"]


def test_hold_above_usl_rejected(db):
    r = handle(req(), parser_model=FakeStructured(parsed(eqp_id="ETCH-02", chamber="CH-B", sensors=["반사전력"], hold=35.0)),
               generator_model=FakeStructured(GOOD_LOGIC))
    assert r.error_kind == "missing_info" and "USL" in r.error


def test_fixed_slots_come_from_facts():
    f = fx.Facts("fdc_interlock", "ETCH-02", "CH-B", "ETCH_GATE", "ETCH",
                 [fx.SensorMeta("ETCH", "RF_REFL_PWR", "W", 10, 0, 30)], [], fx.Thresholds(14.0, 16.0, 3, 2, "mean", "user"))
    s = generator.fixed_slots(f)
    assert (s["CLASS_NAME"], s["SENSOR_ID"], s["WARN"], s["HOLD"]) == ("FdcInterlock", "RF_REFL_PWR", "14.0", "16.0")
    f2 = fx.Facts("spec_monitor", "ETCH-02", "CH-B", "ETCH_GATE", "ETCH", [], [], fx.Thresholds(source="recipe_spec"))
    assert generator.fixed_slots(f2)["SENSOR_ID"] == "*"
