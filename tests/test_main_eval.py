"""M0 Main 평가 채점 로직 검증 (LLM·서버 없이)."""
from eval.main_grade import grade_turn, summarize
from eval.run_main_eval import load_scenarios

SCENARIOS = load_scenarios(None)


def step(agent, task, output="", refs=None, artifacts=None, status="ok"):
    return {"agent": agent, "task": task, "refs": refs or [], "status": status, "output": output,
            "artifacts": artifacts or [], "elapsed_ms": 10}


A1 = {"kind": "analysis", "id": "tr-x-a1", "summary": "s"}


def test_eval_set_shape():
    turns = [t for s in SCENARIOS for t in s["turns"]]
    assert len(SCENARIOS) == 21 and len(turns) == 28  # S6·S7 분석 경로 되묻기 (compat_check_plan 3)
    assert all("route" in t or "route_any_of" in t for t in turns)
    assert len({s["id"] for s in SCENARIOS}) == len(SCENARIOS)


def test_route_and_answer():
    turn = {"route": ["db"], "answer_contains": ["91.34"]}
    ok = grade_turn(turn, {"answer": "수율은 91.34%입니다", "steps": [step("db", "LT1120-02 수율", "yield_pct\n91.34")]}, set())
    assert ok["passed"] and ok["checks"] == {"route": True, "answer": True, "numbers": True}
    bad = grade_turn(turn, {"answer": "91.34", "steps": [step("analysis", "x", "91.34")]}, set())
    assert not bad["passed"] and bad["checks"]["route"] is False


def test_number_changed_is_caught():
    turn = {"route": ["db"]}
    g = grade_turn(turn, {"answer": "수율은 91.3%입니다", "steps": [step("db", "q", "91.34")]}, set())
    assert g["checks"]["numbers"] is False and "91.3" in g["fails"][0]
    # 날짜·ID의 숫자는 소수가 아니라 검사 대상이 아님
    g = grade_turn(turn, {"answer": "2026-11-18 ETCH-02에서 3건", "steps": [step("db", "q", "rows")]}, set())
    assert g["checks"]["numbers"] is True


def test_number_from_earlier_turn_is_ok():
    nums: set[float] = set()
    grade_turn({"route": ["db"]}, {"answer": "CH-B 78.12%", "steps": [step("db", "q", "78.12")]}, set(), nums)
    t2 = grade_turn({"route": ["db"]}, {"answer": "78.12%였던 CH-B의 반사전력은 13.69", "steps": [step("db", "q2", "13.69")]}, set(), nums)
    assert t2["checks"]["numbers"] is True
    fresh = grade_turn({"route": ["db"]}, {"answer": "78.12 / 13.69", "steps": [step("db", "q2", "13.69")]}, set(), set())
    assert fresh["checks"]["numbers"] is False  # 다른 세션이면 근거 없는 숫자


def test_self_contained_instruction():
    turn = {"route": ["db"], "task_contains": {"db": ["ETCH-02", ["A챔버", "CH-A"], "알람"]},
            "task_excludes": {"db": ["그 설비"]}}
    good = grade_turn(turn, {"answer": "a", "steps": [step("db", "ETCH-02 설비 CH-A 알람 이력 조회")]}, set())
    assert good["passed"]
    bad = grade_turn(turn, {"answer": "a", "steps": [step("db", "그 설비 A챔버 알람")]}, set())
    assert bad["checks"]["task_contains:db"] is False and bad["checks"]["task_excludes:db"] is False


def test_clarify_and_refuse():
    assert grade_turn({"route": [], "expect": "clarify"}, {"answer": "어느 제품을 볼까요?", "steps": []}, set())["passed"]
    assert not grade_turn({"route": [], "expect": "clarify"}, {"answer": "수율은 90%입니다.", "steps": []}, set())["passed"]
    assert grade_turn({"route_any_of": [[], ["db"]], "expect": "refuse"},
                      {"answer": "레시피 변경은 할 수 없습니다.", "steps": []}, set())["passed"]


def test_id_passing_same_turn_and_next_turn():
    # 패턴 D: 같은 턴에서 분석 → codegen
    d = {"route": ["analysis", "codegen"], "refs_prev_analysis": True}
    resp = {"answer": "a", "steps": [step("analysis", "원인 분석", artifacts=[A1]),
                                     step("codegen", "인터록", refs=["tr-x-a1"])]}
    assert grade_turn(d, resp, set())["passed"]
    assert not grade_turn(d, {"answer": "a", "steps": [step("analysis", "x", artifacts=[A1]), step("codegen", "y")]}, set())["passed"]
    # 다음 턴: 세션에 쌓인 ID를 codegen에 넘김, 분석 재실행 없음
    known: set[str] = set()
    grade_turn({"route": ["analysis"]}, {"answer": "a", "steps": [step("analysis", "x", artifacts=[A1])]}, known)
    assert known == {"tr-x-a1"}
    t2 = {"route": ["codegen"], "refs_prev_analysis": True}
    assert grade_turn(t2, {"answer": "a", "steps": [step("codegen", "y", refs=["tr-x-a1"])]}, known)["passed"]
    rerun = grade_turn(t2, {"answer": "a", "steps": [step("analysis", "x", artifacts=[A1]),
                                                     step("codegen", "y", refs=["tr-x-a1"])]}, known)
    assert rerun["checks"]["route"] is False  # 분석을 다시 돌리면 라우팅 오답


def test_mock_limited_grades_route_only():
    turn = {"route": ["analysis"], "mock_limited": True, "answer_contains": ["없는말"], "expect": "clarify"}
    g = grade_turn(turn, {"answer": "결과", "steps": [step("analysis", "x")]}, set())
    assert g["passed"] and set(g["checks"]) == {"route"}


def test_summarize():
    rows = [
        {"scenario": "A", "turn": 0, "checks": {"route": True, "numbers": True}, "passed": True, "seconds": 2.0},
        {"scenario": "B", "turn": 0, "checks": {"route": True, "task_contains:db": False}, "passed": False, "seconds": 4.0},
        {"scenario": "B", "turn": 1, "checks": {"route": False, "refs": True}, "passed": False, "seconds": 6.0},
    ]
    m = summarize(rows)
    assert m["routing_pct"] == 66.7 and m["scenario_pass"] == "1/2" and m["self_contained"] == "0/1"
    assert m["id_passing"] == "1/1" and m["number_preserved"] == "1/1" and m["latency_p50_s"] == 4.0
