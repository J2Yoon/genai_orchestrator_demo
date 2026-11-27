"""분석 결론 기록 v1.3 — 원인 센서·핵심 수치 칸, 저장 검사, 답-기록 대조 (LLM 없음). docs/conclusion_schema_plan.md"""
import pytest

from agents.analysis_agent import state as st
from agents.analysis_agent import tools as at
from agents.analysis_agent.handler import record_gaps, repair_request
from contracts import store
from contracts.analysis_schema import AnalysisRecord

EV = "ETCH_GATE ETCH-02 CH-B 78.12 CH-A 90.91 RF_REFL_PWR 11.15 27.02 PARTICLE"


def record(**kw):
    base = {"type": "root_cause", "verdict": "cause_found", "period": {"from": "2026-11-16", "to": "2026-11-22"},
            "root_cause": {"step": "ETCH_GATE", "eqp_id": "ETCH-02", "chamber": "CH-B", "sensor": "RF_REFL_PWR",
                           "evidence": "e"},
            "onset": "2026-11-18", "defect_signature": {"class": "PARTICLE"},
            "key_numbers": [{"label": "CH-B 수율", "value": 78.12, "unit": "%"}]}
    base.update(kw)
    return base


@pytest.fixture
def s(monkeypatch):
    saved = {}
    monkeypatch.setattr(store, "save_analysis", lambda r: saved.__setitem__(r.analysis_id, r))
    monkeypatch.setattr(store, "load_analysis", lambda i: saved[i])
    with st.analysis_state("tr-00000000cs") as state:
        state.evidence_text.append(EV)
        state.db_text.append(EV)
        state.skills_read.append("root_cause_commonality")
        yield state


def test_old_record_still_reads():
    r = AnalysisRecord.model_validate({"analysis_id": "x", "type": "trend", "period": {"from": "2026-11-16", "to": "2026-11-22"},
                                       "root_cause": {"step": "S", "eqp_id": "E", "chamber": "C"}})
    assert r.root_cause.sensor is None and r.key_numbers == []


def test_save_requires_conclusion_fields(s):
    assert "root_cause가 없다" in at.save_analysis_impl(record(root_cause=None))
    assert "onset" in at.save_analysis_impl(record(onset=None))
    no_sensor = record()
    no_sensor["root_cause"] = {**no_sensor["root_cause"], "sensor": None}
    assert "root_cause.sensor" in at.save_analysis_impl(no_sensor)  # 센서를 조회했는데 원인 센서 없음
    assert "99.99" in at.save_analysis_impl(record(key_numbers=[{"label": "x", "value": 99.99}]))  # 근거 없는 수치
    assert s.analysis_ids == []


def test_skill_example_sensor_does_not_count_as_queried(s):
    s.db_text[:] = ["ETCH-02 CH-B 78.12"]  # DB에서는 센서를 조회하지 않음
    s.evidence_text.append("skill 예시: HEATER_TEMP")
    r = record()
    r["root_cause"] = {**r["root_cause"], "sensor": None}
    assert at.save_analysis_impl(r).startswith("저장 완료")


def test_save_accepts_none_sensor_and_alias(s):
    none = record()
    none["root_cause"] = {**none["root_cause"], "sensor": "NONE"}
    assert at.save_analysis_impl(none).startswith("저장 완료")
    alias = record()
    alias["root_cause"] = {**alias["root_cause"], "sensor": "반사전력"}
    assert at.save_analysis_impl(alias).startswith("저장 완료")
    assert store.load_analysis(s.analysis_ids[-1]).root_cause.sensor == "RF_REFL_PWR"


def test_unseen_cause_sensor_rejected(s):
    r = record()
    r["root_cause"] = {**r["root_cause"], "sensor": "ESC_TEMP"}  # 실제 센서지만 조회한 적 없음
    assert "ESC_TEMP" in at.save_analysis_impl(r)


def test_answer_must_carry_record(s):
    at.save_analysis_impl(record())
    full = "결론: ETCH-02 B챔버, 반사전력 상승이 11월 18일부터. 근거: 파티클 결함 집중"
    assert record_gaps(full, s) == []
    gaps = record_gaps("결론: ETCH-02 CH-B 11-18부터 이상. 근거: PARTICLE", s)
    assert gaps == ["원인 센서 RF_REFL_PWR"]
    gaps = record_gaps("결론: ETCH-02 CH-A. 근거: RF_REFL_PWR", s)
    assert "원인 챔버 CH-B" in gaps and "이상 시작일 2026-11-18" in gaps and "결함 유형 PARTICLE" in gaps
    assert "원인 챔버 CH-B" in repair_request([], [], gaps=gaps)


def test_missing_save_and_other_skills(s):
    assert record_gaps("결론: 아무거나", s) == ["save_analysis"]
    assert "save_analysis로 먼저 저장" in repair_request([], [], gaps=["save_analysis"])
    s.skills_read[:] = ["yield_trend"]
    assert record_gaps("결론: 아무거나", s) == []  # 원인 분석이 아니면 검사 안 함


def test_no_defect_signature_falls_back_to_b33(s):
    at.save_analysis_impl(record(defect_signature=None))
    assert record_gaps("결론: ETCH-02 CH-B RF_REFL_PWR 11-18", s) == ["결함 유형"]
    assert "결함 유형" in repair_request([], [], gaps=["결함 유형"])
    assert record_gaps("결론: ETCH-02 CH-B RF_REFL_PWR 11-18. 결함 데이터는 없어 확인하지 못함", s) == []
