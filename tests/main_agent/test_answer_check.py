"""Main 답 대조 (LLM 없음) — docs/main_answer_check_plan.md."""
import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from agents.main_agent import answer_check as ac
from agents.main_agent import session as sess
from agents.main_agent import tools as mt
from agents.main_agent.agent import build_agent
from agents.main_agent.server import handle_chat
from contracts.log_utils import read_events
from contracts.schemas import AgentResponse

TABLE = "[조건] 지난주\n```csv\neqp,chamber,yield_pct\nETCH-01,CH-A,91.28\nETCH-01,CH-B,91.26\nETCH-02,CH-A,90.91\nETCH-02,CH-B,78.12\n```"
STEPS = [{"agent": "db", "status": "ok", "task": "수율 조회", "output": TABLE}]
EV = ac.evidence_values(STEPS, [], "")


class Fake(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def fake(*contents):
    return Fake(messages=iter([AIMessage(content=c) for c in contents]))


# ---------------- 숫자 ----------------
def test_values_in_evidence_pass_and_integers_dates_ignored():
    assert ac.number_issues("CH-B 78.12%, CH-A 90.91% (웨이퍼 152장, 2026-11-16 ~ 11-22, LT1120-02)", EV) == []


def test_rounded_and_invented_numbers_are_classified():
    out = ac.number_issues("CH-B가 78.12%로 낮고 나머지는 90.9~91.3%입니다. 약 2.4배 차이.", EV)
    assert [(x["value"], x["kind"]) for x in out] == [("90.9", "반올림"), ("91.3", "반올림"), ("2.4", "근거 없음")]
    assert out[0]["near"] == ["90.91"] and out[1]["near"] == ["91.26", "91.28"]


def test_main_computed_difference_is_not_allowed():
    assert [x["value"] for x in ac.number_issues("CH-A 90.91% 대비 CH-B 78.12% (12.79%p 낮음)", EV)] == ["12.79"]
    with_diff = ac.evidence_values(STEPS + [{"agent": "analysis", "status": "ok", "output": "차이 12.79%p"}], [], "")
    assert ac.number_issues("12.79%p 낮음", with_diff) == []  # 하위 결과에 그 값이 있으면 통과


def test_user_can_ask_for_rounding_and_user_numbers_count():
    assert ac.number_issues("나머지는 90.9~91.3%", EV, "소수 첫째 자리까지만 보여줘") == []
    assert ac.number_issues("약 90.9%", EV, "대략 얼마야?") == []
    assert [x["value"] for x in ac.number_issues("2.4배", EV, "소수 첫째 자리까지만")] == ["2.4"]  # 반올림 허용이 지어낸 값까지 봐주지 않는다
    assert ac.number_issues("기준 85.5%보다 낮습니다", ac.evidence_values(STEPS, [], "85.5% 밑으로 떨어진 챔버는?")) == []


def test_prior_tool_results_are_evidence_and_no_evidence_means_no_judgement():
    assert ac.check("아까 본 CH-B는 78.12%였습니다", [], [TABLE], "아까 그 값 뭐였지").numbers == []
    assert ac.check("안녕하세요! 버전 1.5입니다", [], [], "안녕").numbers == []  # 근거가 없으면 판단하지 않는다


# ---------------- 실패한 단계 ----------------
def test_mixed_turn_detected_and_status_table():
    steps = [{"agent": "db", "status": "ok", "task": "D1X 제품 수율 조회", "output": "90.85"},
             {"agent": "db", "status": "missing_info", "task": "[사용자 질문 — 원문]\nD1X와 D1Y\n[Main 해석]\nD1Y 제품 수율 조회",
              "output": "[정보 부족] D1Y — 등록된 제품 없음. 후보: D1X-8G, N2Y-512"}]
    assert ac.is_mixed(steps) and not ac.is_mixed(steps[:1]) and not ac.is_mixed(steps[1:])
    t = ac.status_table(steps)
    assert "1. DB 조회 — D1X 제품 수율 조회 → 성공" in t and "2. DB 조회 — D1Y 제품 수율 조회 → 성공하지 못함: 정보 부족" in t
    assert "사유(하위 agent가 돌려준 그대로): [정보 부족] D1Y — 등록된 제품 없음" in t  # 사유 없이 주면 검수가 이유를 바꿔 쓴다
    assert t.count("사유(") == 1  # 성공한 단계에는 사유를 붙이지 않는다
    p = ac.repair_prompt("D1X, D1Y 모두 조회 완료", ac.check("D1X, D1Y 모두 조회 완료", steps, [], ""), steps)
    assert "[문제 2 — 단계별 실제 상태]" in p and "[문제 1" not in p and p.endswith("D1X, D1Y 모두 조회 완료")


# ---------------- 다시 쓰기 ----------------
BAD = "CH-B가 78.12%로 낮고 나머지는 90.9~91.3%입니다."
GOOD = "CH-B가 78.12%로 낮고 나머지는 90.91~91.28%입니다."


def test_repair_adopted_only_when_better():
    r = ac.run(BAD, STEPS, [], "수율 보여줘", model=fake(GOOD))
    assert r["repaired"] and r["answer"] == GOOD and r["remaining"] == [] and r["before"]["numbers"] == ["90.9(반올림)", "91.3(반올림)"]
    r = ac.run(BAD, STEPS, [], "수율 보여줘", model=fake("나머지는 90.9~91.3%, 약 2.4배"))  # 더 나빠짐
    assert not r["repaired"] and r["answer"] == BAD and r["skipped"] == "not_better" and r["remaining"] == ["90.9", "91.3"]
    r = ac.run(BAD, STEPS, [], "수율 보여줘", model=fake("나머지는 90.9~91.28%"))  # 일부만 고침 → 채택, 남은 것은 밝힘
    assert r["repaired"] and r["remaining"] == ["90.9"]


def test_repair_skipped_without_model_time_or_need():
    assert ac.run(GOOD, STEPS, [], "q", model=fake("x"))["repaired"] is False  # 문제 없음 → 호출 없음
    assert ac.run(BAD, STEPS, [], "q", model=None)["skipped"] == "no_model"
    assert ac.run(BAD, STEPS, [], "q", model=fake(GOOD), remaining_s=5)["skipped"] == "time"
    assert ac.limit_note(["90.9", "91.3"])["kind"] == "검증" and ac.limit_note([]) is None


# ---------------- 서버 연결 ----------------
@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(mt, "call_agent", lambda *a, **k: AgentResponse.ok(TABLE))
    sess.reset_sessions()


def agent_with(final):
    return build_agent(model=Fake(messages=iter([
        AIMessage(content="", tool_calls=[{"name": "call_db_agent", "args": {"task": "게이트 식각 챔버별 수율 조회"}, "id": "c1"}]),
        AIMessage(content=final)])))


def test_server_repairs_answer_and_memory(db):
    a = agent_with(BAD)
    out = handle_chat("게이트 식각 챔버별 수율 보여줘", "s-ac1", agent=a, check_model=fake(GOOD))
    assert out["answer"] == GOOD and not any(x["kind"] == "검증" for x in out["limits"])
    last = a.get_state({"configurable": {"thread_id": out["session_id"]}}).values["messages"][-1]
    assert last.content == GOOD  # 대화 기억의 마지막 답도 고친 답
    ev = list(read_events("main", event="summary", trace_id=out["trace_id"]))[-1]
    assert ev["answer_check"]["repaired"] is True and ev["answer_check"]["before"]["numbers"] == ["90.9(반올림)", "91.3(반올림)"]


def test_server_flags_when_not_repaired(db):
    out = handle_chat("게이트 식각 챔버별 수율 보여줘", "s-ac2", agent=agent_with(BAD))  # 검수 모델 없음(가짜 agent) → 표시만
    assert out["answer"] == BAD and out["limits"][0]["kind"] == "검증" and "90.9, 91.3" in out["limits"][0]["text"]


def test_server_no_extra_work_for_clean_or_chat_turns(db, monkeypatch):
    out = handle_chat("게이트 식각 챔버별 수율 보여줘", "s-ac3", agent=agent_with(GOOD), check_model=fake("바뀌면 안 됨"))
    assert out["answer"] == GOOD
    hello = build_agent(model=Fake(messages=iter([AIMessage(content="안녕하세요. 버전 1.5 도우미입니다")])))
    out = handle_chat("안녕", "s-ac4", agent=hello, check_model=fake("바뀌면 안 됨"))
    assert out["answer"].startswith("안녕하세요") and out["limits"] == []
    monkeypatch.setenv("MAIN_ANSWER_CHECK", "0")
    out = handle_chat("게이트 식각 챔버별 수율 보여줘", "s-ac5", agent=agent_with(BAD), check_model=fake(GOOD))
    assert out["answer"] == BAD  # 끄면 검사하지 않는다
