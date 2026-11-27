"""T5 Part 2 C 방식: DB agent에 Main 해석 + 사용자 원문 + 앞 질문 원문 (LLM 없음) — docs/relay_c_plan.md."""
from types import SimpleNamespace

from agents.main_agent import db_passthrough as dp
from agents.main_agent import state as st
from agents.main_agent import tools as mt
from agents.main_agent.prompts import build_system_prompt
from contracts.schemas import AgentResponse


def turn(user, statuses=(), task="", cancelled=False, asked=False, agent="db"):
    return SimpleNamespace(user=user, cancelled=cancelled, asked=asked,
                           calls=[{"agent": agent, "task": task, "refs": [], "status": s} for s in statuses])


# ---------------- 조립 ----------------
def test_compose_three_blocks_and_display():
    t = dp.compose("그 설비 A챔버는?", "ETCH-02 설비 A챔버의 알람 이력 조회", "ETCH-02 B챔버 알람 이력 보여줘")
    assert t == (f"{dp.ORIGINAL_HEAD}\n그 설비 A챔버는?\n{dp.PREVIOUS_HEAD}\nETCH-02 B챔버 알람 이력 보여줘\n"
                 f"{dp.INTERP_HEAD}\nETCH-02 설비 A챔버의 알람 이력 조회")
    assert dp.display(t) == "ETCH-02 설비 A챔버의 알람 이력 조회"
    assert dp.block(t, dp.ORIGINAL_HEAD) == "그 설비 A챔버는?"
    assert dp.PREVIOUS_HEAD not in dp.compose("LT1120-02 수율", "LT1120-02 Lot 수율 조회")  # 첫 턴은 앞 질문 없음


def test_previous_question_is_last_db_original():
    first = dp.compose("ETCH-02 B챔버 알람 이력 보여줘", "ETCH-02 B챔버 알람 이력 조회")
    turns = [turn("ETCH-02 B챔버 알람 이력 보여줘", ["ok"], first), turn("고마워")]  # 둘째 턴은 하위 호출 없음
    assert dp.previous_question(turns) == "ETCH-02 B챔버 알람 이력 보여줘"
    assert dp.previous_question([turn("분석", ["ok"], "x", agent="analysis")]) == ""  # DB를 안 불렀으면 없음
    assert dp.previous_question([]) == ""


def test_clarify_join_db_and_main_asked_s3():
    prev = [turn("LT1120-02 수율", ["ok"]), turn("수율 보여줘", ["missing_info"])]  # DB가 되물음
    assert dp.original_question("D1X 제품, 지난주", prev) == f"수율 보여줘\n{dp.CLARIFY_MARK} D1X 제품, 지난주"
    asked = [turn("수율 보여줘", asked=True)]  # Main이 직접 되물음 (S3)
    assert dp.original_question("D1X 제품, 지난주", asked) == f"수율 보여줘\n{dp.CLARIFY_MARK} D1X 제품, 지난주"
    assert dp.original_question("새 질문", [turn("안녕")]) == "새 질문"  # 되묻지 않은 턴은 합치지 않음
    assert dp.original_question("새 질문", [turn("되묻기", ["missing_info"], cancelled=True)]) == "새 질문"


# ---------------- 검사 ----------------
def test_invented_period_blocked_b11():
    q = "ETCH-02 B챔버 알람 이력 보여줘"
    assert "기간" in dp.check(q, "ETCH-02 CH-B 최근 7일 알람 이력 조회")
    assert "기간" in dp.check(q, "2026-11-17 ~ 2026-11-23 ETCH-02 CH-B 알람 이력 조회")
    assert dp.check(q, "ETCH-02 CH-B 알람 이력 조회") is None


def test_resolving_what_user_said_is_allowed():
    assert dp.check("지난주 ETCH_GATE 설비별 수율 보여줘", "2026-11-16 ~ 2026-11-22 ETCH_GATE 설비별 수율 조회") is None
    # 앞 질문 원문에 시간 표현이 있으면 이어 쓴 기간은 지어낸 게 아니다
    assert dp.check("그중 A챔버만", "2026-11-16 ~ 2026-11-22 ETCH-02 A챔버 수율 조회", previous="지난주 ETCH-02 챔버별 수율") is None
    known = "2026-11-16 ~ 2026-11-22 ETCH_GATE 설비·챔버별 수율 조회"
    assert dp.check("그중 A챔버만", "2026-11-16 ~ 2026-11-22 A챔버 수율", known_text=known) is None
    assert dp.check("그중 A챔버만", "2026-11-01 ~ 2026-11-07 A챔버 수율", known_text=known) is not None


def test_sql_long_empty_blocked():
    q = "알람 이력"
    assert "SQL" in dp.check(q, "SELECT * FROM equipment_event")
    assert "SQL" in dp.check(q, "event_type 알람 조회")
    assert "길다" in dp.check(q, "가" * 301)
    assert "비어" in dp.check(q, "  ")
    assert dp.check("RF_REFL_PWR 스펙 알려줘", "RF_REFL_PWR 레시피 스펙 조회") is None  # 대문자 ID는 컬럼 이름이 아니다


# ---------------- Main 도구 ----------------
def test_tool_sends_three_blocks_and_blocks_invented_period(monkeypatch):
    sent = []
    monkeypatch.setattr(mt, "call_agent", lambda agent, task, refs, timeout=None: sent.append(task) or AgentResponse.ok("ok"))
    with st.turn_state("tr-00000000p1", "", "ETCH-02 B챔버 알람 이력 보여줘"):
        mt.call_db_agent_passthrough_impl("ETCH-02 CH-B 알람 이력 조회")
        mt.call_db_agent_passthrough_impl("ETCH-02 CH-B 최근 7일 알람 이력 조회")
        s = st.current()
        assert s.steps[-1].status == "blocked" and s.steps[-1].error == {"code": "TASK_REJECTED"}
    assert len(sent) == 1 and dp.block(sent[0], dp.ORIGINAL_HEAD) == "ETCH-02 B챔버 알람 이력 보여줘"
    assert dp.block(sent[0], dp.INTERP_HEAD) == "ETCH-02 CH-B 알람 이력 조회"


def test_tool_selection_and_prompt_follow_setting(monkeypatch):
    monkeypatch.setenv("MAIN_DB_PASSTHROUGH", "0")  # 옛 방식 (끄면)
    assert "task" in mt.build_tools()[0].args and "시스템이 함께 보낸다" not in build_system_prompt("2026-11-24")
    monkeypatch.delenv("MAIN_DB_PASSTHROUGH", raising=False)  # 기본값 = C 방식
    assert set(mt.build_tools()[0].args) == {"task"}
    p = build_system_prompt("2026-11-24")
    assert "사용자 원문은 시스템이 함께 보낸다" in p and p.index("함께 보낸다") < p.index("# 날짜 표")


def test_progress_and_memo_show_interpretation():
    from agents.main_agent.session import Session
    from contracts.progress import plain_task
    t = dp.compose("그 Lot 웨이퍼별 수율도 보여줘", "LT1120-02 Lot 웨이퍼별 수율 조회")
    assert plain_task(t) == "LT1120-02 Lot 웨이퍼별 수율"
    s = Session("s-memo-c")
    s.record_turn("q", [{"agent": "db", "task": t, "refs": [], "status": "ok"}])
    assert "- db: LT1120-02 Lot 웨이퍼별 수율 조회" in s.memo(2)


def test_main_asked_turn_recorded():
    from agents.main_agent.session import Session
    s = Session("s-asked")
    s.record_turn("수율 보여줘", [], asked=True)
    s.record_turn("LT1120 수율", [{"agent": "db", "task": "t", "refs": [], "status": "ok"}], asked=True)
    assert s.turns[0].asked and not s.turns[1].asked  # 하위 호출이 있으면 되묻기 아님


# ---------------- 채점기 (docs/relay_c_plan.md 5-1) ----------------
def test_grader_reads_interpretation_only():
    from eval.main_grade import grade_turn
    good = dp.compose("그 설비 A챔버는?", "ETCH-02 설비 A챔버의 알람 이력 조회", "ETCH-02 B챔버 알람 이력 보여줘")
    bad = dp.compose("그 설비 A챔버는?", "그 설비 A챔버 조회", "ETCH-02 B챔버 알람 이력 보여줘")
    turn_spec = {"route": ["db"], "task_contains": {"db": ["ETCH-02", ["A챔버", "CH-A"], "알람"]}, "task_excludes": {"db": ["그 설비"]}}

    def run(task):
        return grade_turn(turn_spec, {"answer": "답", "steps": [{"agent": "db", "task": task, "status": "ok", "output": ""}]}, set())

    assert run(good)["checks"]["task_excludes:db"] and run(good)["checks"]["task_contains:db"]
    r = run(bad)
    assert not r["checks"]["task_excludes:db"] and not r["checks"]["task_contains:db"]  # 해석 칸에서 못 풀면 지금처럼 감점
    old = run("ETCH-02 설비 A챔버의 알람 이력 조회")  # 칸 없는 옛 형식
    assert old["checks"]["task_excludes:db"] and old["checks"]["task_contains:db"]
