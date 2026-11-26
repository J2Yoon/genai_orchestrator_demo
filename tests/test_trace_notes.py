"""U0: 판단 근거 '어떻게 찾았나' — 실행 기록에서 코드가 만든다 (LLM 없음)."""
from types import SimpleNamespace

import pytest

from agents.analysis_agent import notes as an
from agents.analysis_agent import state as ast
from agents.codegen_agent import facts as fx
from agents.codegen_agent import notes as cn
from agents.db_agent import notes as dn
from agents.db_agent.knowledge import get_knowledge
from agents.main_agent import notes as mn
from contracts.schemas import AgentResponse, TraceNote

K = get_knowledge()
SQL = """SELECT h.eqp_id, h.chamber, ROUND(100.0*SUM(y.good_die)/SUM(y.total_die),2) AS yield_pct
FROM wafer_history h JOIN wafer_yield y ON y.wafer_id = h.wafer_id
WHERE h.step_id = 'ETCH_GATE' AND h.track_in >= '2026-11-16' AND h.track_in < '2026-11-23'
  AND h.eqp_id IN ('ETCH-01', 'ETCH-02') GROUP BY h.eqp_id, h.chamber"""
SR = SimpleNamespace(metric="설비·챔버별 수율(die 합계)", assumptions=["제품 미지정 → 전 제품 포함"])


# ---------------- DB ----------------
def test_db_notes_come_from_executed_sql():
    notes = {n.kind: n.text for n in dn.build_notes(K, SQL, 4, SR)}
    assert notes["해석"] == "조회 대상: 설비·챔버별 수율(die 합계)"
    assert notes["데이터"] == "본 데이터: 공정 이력 + EDS 수율 · 결과 4행"  # 테이블 이름이 아니라 스키마의 한글 설명
    assert "ETCH_GATE" in notes["조건"] and "ETCH-01, ETCH-02" in notes["조건"]
    assert "2026-11-16 ~ 2026-11-23 전까지" in notes["조건"]  # '<'는 그 날짜 전까지
    assert notes["가정"] == "제품 미지정 → 전 제품 포함"
    assert all(n.agent == "db" for n in dn.build_notes(K, SQL, 4, SR))


def test_db_notes_never_mention_what_sql_did_not_use():
    text = " ".join(n.text for n in dn.build_notes(K, "SELECT product_id FROM lot WHERE lot_id = 'LT1120-02'", 1))
    assert "수율" not in text and "공정 이력" not in text  # 실행하지 않은 테이블은 근거에 없다
    assert "LT1120-02" in text and "SELECT" not in text and "lot_id" not in text  # SQL 원문·컬럼 이름은 안 보임


def test_db_notes_between_and_long_in_list():
    sql = ("SELECT * FROM equipment_event WHERE event_time BETWEEN '2026-11-01' AND '2026-11-30' "
           "AND eqp_id IN ('A','B','C','D','E','F','G')")
    cond = next(n.text for n in dn.build_notes(K, sql, 3) if n.kind == "조건")
    assert "2026-11-01 ~ 2026-11-30" in cond and "전까지" not in cond and "외 2개" in cond


def test_db_notes_fill_template_params():  # 정형 쿼리(:매개변수)도 실제 값으로
    sql = "SELECT * FROM wafer_history WHERE eqp_id = :eqp AND track_in >= :start AND track_in < :end"
    cond = next(n.text for n in dn.build_notes(K, sql, 5, params={"eqp": "ETCH-02", "start": "2026-11-16", "end": "2026-11-23"})
                if n.kind == "조건")
    assert "ETCH-02" in cond and "2026-11-16 ~ 2026-11-23 전까지" in cond


def test_db_notes_survive_bad_sql():
    assert dn.build_notes(K, "SELEC nonsense", 0) == []


# ---------------- 분석 ----------------
def test_analysis_notes_from_plan_skill_docs_and_db():
    s = ast.AnalysisState()
    s.skills_read = ["root_cause_commonality"]
    s.docs_found = ["SOP-YLD-002 수율 분석 표준 절차"]
    s.db_notes = [TraceNote(kind="데이터", text="본 데이터: 공정 이력 · 결과 700행", agent="db")]
    plan = SimpleNamespace(question="지난주 수율 하락 원인", target=["ETCH_GATE"],
                           period=SimpleNamespace(start="2026-11-16", end="2026-11-22"), assumptions=["전 제품"])
    notes = an.build_notes(s, plan)
    kinds = [n.kind for n in notes]
    text = " | ".join(n.text for n in notes)
    assert "원인 분석(공통성)" in text and "카이제곱" in text and "die 합계" in text and "SOP-YLD-002" in text
    assert "2026-11-16 ~ 2026-11-22" in text and kinds.count("데이터") == 1
    assert notes[-1].agent == "db" and notes[0].agent == "analysis"


def test_analysis_notes_without_skill_or_plan_are_minimal():
    assert an.build_notes(ast.AnalysisState(), None) == []


# ---------------- 코드 생성 ----------------
def test_codegen_notes():
    f = fx.Facts("fdc_interlock", "ETCH-02", "CH-B", "ETCH_GATE", "ETCH",
                 sensors=[fx.SensorMeta("ETCH", "RF_REFL_PWR", "W", 10, 0, 30)],
                 thresholds=fx.Thresholds(14.0, 16.0, 3, 2, "mean", "analysis:tr-demo-a1"), analysis_id="tr-demo-a1")
    res = SimpleNamespace(ok=True, tests_passed=6, tests_total=6,
                          replay={"bad_total": 165, "bad_caught_before_or_at": 110, "good_held": 2})
    text = " | ".join(n.text for n in cn.build_notes(SimpleNamespace(sensors=["반사전력"]), f, res))
    assert "'반사전력' → RF_REFL_PWR (W)" in text and "WARN 14.0 / HOLD 16.0" in text and "분석 결과 tr-demo-a1에서" in text
    assert "단위 테스트 6/6" in text and "165장 중 110장" in text


# ---------------- Main 모으기 ----------------
def test_main_collects_in_order_dedups_and_skips_failures():
    steps = [
        {"agent": "db", "status": "missing_info", "task": "수율", "notes": [{"kind": "해석", "text": "x"}]},
        {"agent": "analysis", "status": "ok", "task": "2026-11-16 ~ 2026-11-22 수율 하락 원인 분석", "notes": [
            {"kind": "데이터", "text": "본 데이터: 공정 이력", "agent": "db"},
            {"kind": "해석", "text": "분석 질문: 원인", "agent": "analysis"},
            {"kind": "데이터", "text": "본 데이터: 공정 이력", "agent": "db"},
        ]},
    ]
    out = mn.collect(steps)
    assert [n["kind"] for n in out] == ["전달", "해석", "데이터"]  # 실패 호출 제외, 종류 순서, 중복 제거
    assert [n["agent"] for n in out] == ["main", "analysis", "db"]  # 부른 agent 자신의 근거가 먼저, 하위 근거는 뒤
    assert out[0]["text"].startswith("분석 agent에 보낸 요청: 2026-11-16 ~ 2026-11-22")


def test_contract_backward_compatible():
    r = AgentResponse.model_validate({"status": "ok", "result": "x"})
    assert r.trace_notes == []
    with pytest.raises(Exception):
        TraceNote(kind="아무거나", text="x")  # 종류는 정해진 것만
