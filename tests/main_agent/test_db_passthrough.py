"""T5 Part 2: DB agent에는 사용자 질문을 그대로 (LLM 없음) — docs/relay_plan.md."""
from types import SimpleNamespace

from agents.main_agent import db_passthrough as dp
from agents.main_agent import state as st
from agents.main_agent import tools as mt
from agents.main_agent.prompts import build_system_prompt
from contracts.schemas import AgentResponse

LAST_WEEK = "지난주 = 2026-11-16 ~ 2026-11-22"


def turn(user, statuses, task="", cancelled=False):
    return SimpleNamespace(user=user, cancelled=cancelled,
                           calls=[{"agent": "db", "task": task, "refs": [], "status": s} for s in statuses])


# ---------------- 조립 ----------------
def test_no_context_sends_original_only():
    assert dp.compose("ETCH-02 B챔버 알람 이력 보여줘") == "ETCH-02 B챔버 알람 이력 보여줘"  # 머리표 없음 — 지금과 같은 형식


def test_context_and_part():
    t = dp.compose("그 Lot 웨이퍼별 수율도 보여줘", "그 Lot = LT1120-02")
    assert t == f"{dp.ORIGINAL_HEAD}\n그 Lot 웨이퍼별 수율도 보여줘\n{dp.CONTEXT_HEAD}\n그 Lot = LT1120-02"
    assert dp.compose("ETCH-02 B챔버 알람 이력이랑 CMP-01 PM 이력 보여줘", part="ETCH-02 B챔버 알람 이력") == "ETCH-02 B챔버 알람 이력"
    assert dp.display(t) == "그 Lot 웨이퍼별 수율도 보여줘 (그 Lot = LT1120-02)"


def test_clarify_answer_is_joined_by_code():
    prev = [turn("LT1120-02 수율", ["ok"]), turn("수율 보여줘", ["missing_info"])]
    assert dp.original_question("D1X 제품, 지난주", prev) == f"수율 보여줘\n{dp.CLARIFY_MARK} D1X 제품, 지난주"
    two = prev + [turn("D1X", ["missing_info"])]
    assert dp.original_question("지난주", two) == f"수율 보여줘\n{dp.CLARIFY_MARK} D1X\n{dp.CLARIFY_MARK} 지난주"
    assert dp.original_question("새 질문", [turn("앞 질문", ["ok"])]) == "새 질문"  # 되묻기가 아니면 붙이지 않음
    assert dp.original_question("새 질문", [turn("취소된 되묻기", ["missing_info"], cancelled=True)]) == "새 질문"


# ---------------- 검사 ----------------
def test_invented_period_blocked_b11():
    q = "ETCH-02 B챔버 알람 이력 보여줘"
    assert "기간" in dp.check(q, "기간 = 최근 7일", "")
    assert "기간" in dp.check(q, "2026-11-17 ~ 2026-11-23", "")
    assert dp.check(q, "", "") is None  # 비우면 DB agent가 기본값 + [가정]


def test_resolving_what_user_said_is_allowed():
    assert dp.check("지난주 ETCH_GATE 설비별 수율 보여줘", LAST_WEEK, "") is None
    assert dp.check("그 Lot 웨이퍼별 수율도 보여줘", "그 Lot = LT1120-02", "") is None
    # 후속 질문: 앞 지시문에 이미 있던 기간을 가져오는 것은 지어낸 게 아니다
    known = "2026-11-16 ~ 2026-11-22 ETCH_GATE 설비·챔버별 수율 조회"
    assert dp.check("그중 A챔버만", "그중 = 2026-11-16 ~ 2026-11-22 ETCH_GATE 설비·챔버별 수율 중", "", known) is None
    assert dp.check("그중 A챔버만", "그중 = 2026-11-01 ~ 2026-11-07 수율", "", known) is not None  # 앞에 없던 기간


def test_sql_columns_long_context_and_rewritten_part_blocked():
    q = "ETCH-02 B챔버 알람 이력이랑 CMP-01 PM 이력 보여줘"
    assert "SQL" in dp.check(q, "event_type = ALARM", "")
    assert "SQL" in dp.check(q, "", "SELECT * FROM equipment_event")
    assert "길다" in dp.check(q, "가" * 201, "")
    assert dp.check(q, "", "ETCH-02 B챔버 알람 이력") is None
    assert dp.check(q, "", "CMP-01 PM 이력") is None
    assert "사용자 표현 그대로" in dp.check(q, "", "식각 설비 2호기 경보 발생 내역 전체 목록")
    assert dp.check("RF_REFL_PWR 스펙 알려줘", "", "RF_REFL_PWR 스펙") is None  # 대문자 센서·설비 ID는 컬럼 이름이 아니다


# ---------------- Main 도구 ----------------
def test_tool_sends_original_verbatim(monkeypatch):
    sent = []
    monkeypatch.setattr(mt, "call_agent", lambda agent, task, refs, timeout=None: sent.append(task) or AgentResponse.ok("ok"))
    with st.turn_state("tr-00000000p1", "", "ETCH-02 B챔버 알람 이력 보여줘"):
        mt.call_db_agent_passthrough_impl()
        mt.call_db_agent_passthrough_impl(context="기간 = 최근 7일")
        s = st.current()
        assert s.steps[-1].status == "blocked" and s.steps[-1].error == {"code": "TASK_REJECTED"}
    assert sent == ["ETCH-02 B챔버 알람 이력 보여줘"]  # 원문 그대로 1번, 지어낸 기간은 DB에 가지 않음


def test_tool_selection_and_prompt_follow_setting(monkeypatch):
    monkeypatch.setenv("MAIN_DB_PASSTHROUGH", "0")  # 옛 방식 (끄면)
    assert "task" in mt.build_tools()[0].args and "지시문을 쓰지 않는다" not in build_system_prompt("2026-11-24")
    monkeypatch.delenv("MAIN_DB_PASSTHROUGH", raising=False)  # 기본값 = 켜짐
    args = mt.build_tools()[0].args
    assert set(args) == {"context", "part"}
    p = build_system_prompt("2026-11-24")
    assert "call_db_agent는 지시문을 쓰지 않는다" in p and p.index("지시문을 쓰지 않는다") < p.index("# 날짜 표")
    assert set(mt.build_tools()[1].args) == {"task"}  # 분석 agent는 그대로


def test_progress_shows_original_only():
    from contracts.progress import plain_task
    assert plain_task(dp.compose("그 Lot 웨이퍼별 수율도 보여줘", "그 Lot = LT1120-02")) == "그 Lot 웨이퍼별 수율도 보여줘"
