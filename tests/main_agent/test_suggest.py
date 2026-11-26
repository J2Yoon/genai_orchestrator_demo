"""U3: 다음 질문 추천 — 이번 턴의 결과에서 규칙으로, 부서 권한으로 못 쓰는 추천은 뺀다 (LLM 없음)."""
import json

from agents.main_agent.suggest import build
from contracts import store
from contracts.analysis_schema import AnalysisRecord
from contracts.config import get_settings
from contracts.context import request_context
from contracts.schemas import UserInfo

PROC = UserInfo(user_id="proc01", dept="공정설계")
CIRCUIT = UserInfo(user_id="circuit01", dept="회로설계")


def _analysis_step(user, verdict="cause_found"):
    raw = json.loads((get_settings().mock_data_dir / "mock_responses" / "tr-demo-a1.json").read_text(encoding="utf-8"))
    raw["verdict"] = verdict
    with request_context("tr-u3sugg001", 1, "analysis", user):
        aid = store.save_analysis(AnalysisRecord.model_validate(raw))
    return {"agent": "analysis", "status": "ok", "task": "원인 분석", "artifacts": [{"kind": "analysis", "id": aid}]}, aid


def _build(steps, notes=(), user=PROC, message="지난주 수율 떨어진 원인 분석해줘"):
    with request_context("tr-u3sugg002", 0, "main", user):
        return build(message, steps, list(notes), user)


def test_cause_without_thresholds_suggests_threshold_analysis_first():
    raw = json.loads((get_settings().mock_data_dir / "mock_responses" / "tr-demo-a1.json").read_text(encoding="utf-8"))
    raw.update(verdict="cause_found", thresholds=[])
    raw["root_cause"]["evidence"] = "CH-B에서 RF_REFL_PWR 급등, PARTICLE 증가"
    with request_context("tr-u3sugg003", 1, "analysis", PROC):
        aid = store.save_analysis(AnalysisRecord.model_validate(raw))
    out = _build([{"agent": "analysis", "status": "ok", "task": "x", "artifacts": [{"kind": "analysis", "id": aid}]}])
    assert out[0]["label"] == "인터록 기준값부터 분석하기" and "RF_REFL_PWR" in out[0]["prompt"] and aid in out[0]["prompt"]
    assert "이 원인을 막는 인터록 코드 만들기" not in [s["label"] for s in out]  # 코드 생성이 되물을 것이 뻔하면 권하지 않음


def test_internal_assumptions_are_not_shown():
    from agents.db_agent.notes import user_facing
    assert user_facing("제품 미지정 → 전 제품 포함") and user_facing("기간 미지정 → 최근 7일")
    assert not user_facing("피벗은 각 step_id에 대해 MAX/MIN 또는 조건부 집계(CASE WHEN ...)로 구현")
    assert not user_facing("투입 기준은 wafer_history의 첫 번째 step track_in")


def test_cause_found_suggests_interlock_trend_and_defects():
    step, aid = _analysis_step(PROC)
    out = _build([step])
    labels = [s["label"] for s in out]
    assert labels[0] == "이 원인을 막는 인터록 코드 만들기" and aid in out[0]["prompt"] and "ETCH-02 CH-B" in out[0]["prompt"]
    assert any("RF_REFL_PWR 일별 추이" in x for x in labels) and "같은 기간 결함 유형 보기" in labels
    assert all(s["kind"] == "send" for s in out)


def test_department_without_codegen_gets_no_code_suggestion():
    step, _ = _analysis_step(CIRCUIT)
    labels = [s["label"] for s in _build([step], user=CIRCUIT)]
    assert "이 원인을 막는 인터록 코드 만들기" not in labels and labels  # 조회 추천은 남음


def test_inconclusive_suggests_wider_analysis():
    step, _ = _analysis_step(PROC, verdict="inconclusive")
    assert [s["label"] for s in _build([step])] == ["범위를 넓혀 다시 분석"]


def test_db_only_suggests_cause_analysis():
    out = _build([{"agent": "db", "status": "ok", "task": "수율", "artifacts": []}], message="D1X Lot 수율 보여줘")
    assert out[0]["label"] == "이 결과의 원인 분석하기" and "D1X Lot 수율 보여줘" in out[0]["prompt"]


def test_codegen_suggests_opening_code():
    out = _build([{"agent": "codegen", "status": "ok", "task": "인터록", "artifacts": [{"kind": "code", "id": "tr-x-c123456"}]}])
    assert out == [{"label": "생성된 코드 파일 보기", "kind": "open", "artifact": "tr-x-c123456"}]


def test_assumption_becomes_fill_button_and_cap():
    notes = [{"kind": "가정", "text": "제품 미지정 → 전 제품 포함"}, {"kind": "가정", "text": "기간 미지정 → 최근 7일"}]
    out = _build([{"agent": "db", "status": "ok", "task": "q", "artifacts": []}], notes)
    fills = [s for s in out if s["kind"] == "fill"]
    assert len(fills) == 2 and fills[0]["prompt"].startswith("'제품 미지정 → 전 제품 포함' 말고")
    step, _ = _analysis_step(PROC)
    assert len(_build([step], notes * 3)) <= 4


def test_failed_turn_has_no_suggestions():
    assert _build([{"agent": "db", "status": "missing_info", "task": "q", "artifacts": []}]) == []
