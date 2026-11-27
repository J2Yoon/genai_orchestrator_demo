"""Q1 분석 품질 (LLM 없음) — docs/q1_plan.md: B37·B39 ID 정규화, B36 파생 숫자·남은 시간, B33 결함 유형."""
from contracts.analysis_schema import AnalysisRecord
from contracts.context import request_context

from agents.analysis_agent import ids
from agents.analysis_agent.handler import missing_defect, number_mismatch, repair_request


def rec(step="ETCH_GATE", eqp="ETCH-02", chamber="CH-B", sensor=None):
    data = {"analysis_id": "x", "type": "root_cause" if not sensor else "threshold", "question": "q",
            "period": {"from": "2026-11-16", "to": "2026-11-22"}, "verdict": "cause_found", "onset": "2026-11-18",
            "root_cause": {"step": step, "eqp_id": eqp, "chamber": chamber, "evidence": "e"}, "thresholds": []}
    if sensor:
        data["thresholds"] = [{"sensor": sensor, "unit": "W", "warn": 14.0, "hold": 16.0}]
    return AnalysisRecord.model_validate(data)


# ---------------- B37·B39 ID 정규화 ----------------
def test_ids_kept_and_names_mapped():
    r = rec(step="ILD CMP", eqp="cmp01", chamber="A챔버")
    changes, errors = ids.normalize_record(r)
    assert errors == [] and (r.root_cause.step, r.root_cause.eqp_id, r.root_cause.chamber) == ("CMP_ILD", "CMP-01", "CH-A")
    assert "ILD CMP → CMP_ILD" in changes
    r2 = rec()
    assert ids.normalize_record(r2) == ([], [])  # 이미 ID


def test_sensor_stat_suffix_moves_to_stat():
    r = rec(sensor="RF_REFL_PWR_mean")
    changes, errors = ids.normalize_record(r)
    assert errors == [] and r.thresholds[0].sensor == "RF_REFL_PWR" and r.thresholds[0].stat == "mean"
    r = rec(sensor="반사전력")
    ids.normalize_record(r)
    assert r.thresholds[0].sensor == "RF_REFL_PWR"
    r = rec(sensor="RF_REFL_PWR_max")
    ids.normalize_record(r)
    assert r.thresholds[0].stat == "max"


def test_unknown_or_ambiguous_names_error_with_candidates():
    _, errors = ids.normalize_record(rec(step="이상한 공정"))
    assert errors and "후보" in errors[0] and "ETCH_GATE" in errors[0]
    _, errors = ids.normalize_record(rec(sensor="RF_MAGIC"))
    assert errors and "RF_MAGIC" in errors[0]


def test_save_analysis_returns_failure_for_non_id(monkeypatch):
    from agents.analysis_agent import state as st
    from agents.analysis_agent.tools import save_analysis_impl
    with st.analysis_state("tr-00000000q1") as s:
        s.evidence_text.append("CMP_ILD CMP-01 CH-A")
        bad = rec(step="이상한 공정").model_dump(by_alias=True)
        assert save_analysis_impl(bad).startswith("[실패]")
        good = rec(step="ILD CMP", eqp="CMP-01", chamber="CH-A").model_dump(by_alias=True)
        monkeypatch.setattr("agents.analysis_agent.tools.store.save_analysis", lambda r: None)
        out = save_analysis_impl(good)
        assert out.startswith("저장 완료") and s.id_fixes == ["ILD CMP → CMP_ILD"]


# ---------------- B36 파생 숫자 ----------------
EV = "정상 89.98 문제 88.45 CH-B 78.12 CH-A 88.73"


def test_difference_of_numbers_on_same_line_is_allowed():
    assert number_mismatch("Fab 수율 89.98% → 88.45% (−1.53%p)", EV) == []
    assert number_mismatch("CH-B 78.12% vs CH-A 88.73% (−10.61%p)", EV) == []


def test_wrong_arithmetic_still_caught():
    assert number_mismatch("Fab 수율 89.98% → 88.45% (−1.52%p)", EV) == ["1.52"]


def test_numbers_not_written_together_are_not_combined():
    # 89.98 − 88.45 = 1.53 이지만 그 두 값이 이 줄에 없다 → 지어낸 숫자로 본다
    assert number_mismatch("하락폭은 1.53%p 입니다", EV) == ["1.53"]


def test_ratio_allowed_and_invented_operand_rejected():
    assert number_mismatch("CH-B 78.12 / CH-A 88.73 = 88.04%", EV) == []
    assert "99.99" in number_mismatch("CH-B 78.12 vs 99.99 (21.87%p)", EV)  # 지어낸 값과의 차이는 불인정


# ---------------- B33 결함 유형 ----------------
def test_defect_type_required_for_root_cause():
    rc = ["root_cause_commonality"]
    assert missing_defect("결론: ETCH-02 CH-B. 근거: 편중, 센서 상승", rc)
    assert not missing_defect("근거: PARTICLE 결함이 CH-B에 집중", rc)
    assert not missing_defect("근거: 파티클 증가", rc)
    assert not missing_defect("결함 데이터는 이 기간에 없어 확인하지 못함", rc)
    assert not missing_defect("결론만", ["yield_trend"])  # 원인 분석이 아니면 검사 안 함
    assert "결함 유형" in repair_request([], [], defect=True)


# ---------------- B36 남은 시간 ----------------
def test_repair_skipped_when_deadline_near(monkeypatch):
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    from agents.analysis_agent import handler as h
    from contracts.schemas import AgentRequest

    calls = []

    class Agent:
        def invoke(self, inp, config=None):
            calls.append(1)
            return {"messages": [AIMessage(content="결론: x\n핵심 수치: 12.34\n근거: y\n가정과 한계: z")]}

    monkeypatch.setattr(h, "get_analysis_settings", lambda: type("C", (), {"feature_planner": False, "recursion_limit": 10,
                                                                            "default_period_days": 7})())
    with request_context("tr-00000000q2", 1, "analysis", time_budget_s=30):  # 30초 남음 < 50
        resp = h.handle(AgentRequest(task="t", trace_id="tr-00000000q2", depth=1), agent=Agent())
    assert calls == [1]  # 보완 요청 없이 끝남
    assert "12.34" in resp.result and any("계산 출력에서 확인되지 않은 숫자" in n.text for n in resp.trace_notes)

    calls.clear()
    with request_context("tr-00000000q3", 1, "analysis", time_budget_s=200):
        h.handle(AgentRequest(task="t", trace_id="tr-00000000q3", depth=1), agent=Agent())
    assert calls == [1, 1]  # 시간이 넉넉하면 보완 요청


def test_main_limits_show_unverified_numbers():
    from agents.main_agent.notes import limits
    step = {"agent": "analysis", "status": "ok", "notes": [{"kind": "검증", "text": "계산 출력에서 확인되지 않은 숫자: 12.34"}]}
    out = limits([step])
    assert out and out[0]["kind"] == "검증" and "12.34" in out[0]["text"]
