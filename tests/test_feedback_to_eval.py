"""👎 → 평가 문항 초안 (LLM 없음) — docs/feedback_to_eval_plan.md."""
import time

import yaml

from contracts import qa_store
from eval import feedback_to_eval as fe
from eval.main_grade import grade_turn
from eval.run_main_eval import load_scenarios


def turn(tid, session, question, answer="답", route=("db",), status="ok"):
    qa_store.start_turn(tid, session, "proc01", "공정설계", question)
    qa_store.finish_turn(tid, answer=answer, status=status, route=list(route))
    time.sleep(0.01)  # created_at 순서가 분명하게


def seed():
    turn("tr-00000000a1", "s1", "지난주 게이트 식각 설비·챔버별 수율 보여줘")
    turn("tr-00000000a2", "s1", "취소된 질문", status="cancelled")
    turn("tr-00000000a3", "s1", "그중 제일 낮은 챔버는?", answer="ETCH-02 CH-B 78.1%입니다")
    turn("tr-00000000b1", "s2", "LT1120-02 Lot 수율 알려줘", answer="91.34%")
    turn("tr-00000000c1", "s3", "지난주 원인 분석해줘", route=("analysis",))
    qa_store.set_feedback("tr-00000000a3", "proc01", "down", ["wrong_number"], "소수 둘째 자리까지 나와야 함")
    qa_store.set_feedback("tr-00000000b1", "proc01", "up", [], "")
    qa_store.set_feedback("tr-00000000c1", "proc01", "down", [], "")


def test_down_feedback_becomes_draft_with_context():
    seed()
    scenarios, st = fe.build_candidates(days=0)
    assert st == {"down": 2, "made": 2, "skipped_seen": 0, "skipped_no_question": 0}
    by = {s["source"]["trace_id"]: s for s in scenarios}
    follow = by["tr-00000000a3"]
    assert follow["id"] == "FB-00000000" and follow["needs_review"] is True
    assert [t["user"] for t in follow["turns"]] == ["지난주 게이트 식각 설비·챔버별 수율 보여줘", "그중 제일 낮은 챔버는?"]  # 취소된 턴은 맥락에서 빠짐
    last = follow["turns"][-1]
    assert last["observed_route"] == ["db"] and "78.1" in last["observed_answer"]
    assert "route" not in last and "answer_contains" not in last  # 정답 칸은 사람이 채운다
    assert follow["source"]["comment"] == "소수 둘째 자리까지 나와야 함"
    assert [t["user"] for t in by["tr-00000000c1"]["turns"]] == ["지난주 원인 분석해줘"]  # 첫 질문이면 맥락 없음
    assert "tr-00000000b1" not in by  # 👍는 넣지 않는다


def test_seen_and_missing_question_are_skipped(tmp_path):
    seed()
    qa_store.set_feedback("tr-00000000zz", "proc01", "down", [], "")  # 질의응답 기록이 없는 평가
    scenarios, _ = fe.build_candidates(days=0)
    path = fe.write_candidates(scenarios, out_dir=tmp_path)
    again, st = fe.build_candidates(days=0, seen=fe.seen_trace_ids(extra_dir=tmp_path))
    assert again == [] and st["skipped_seen"] == 2 and st["skipped_no_question"] == 1
    assert path.read_text(encoding="utf-8").startswith("# 평가 문항 초안")


def test_runner_skips_unreviewed_and_reads_reviewed(tmp_path, capsys):
    seed()
    scenarios, _ = fe.build_candidates(days=0)
    path = fe.write_candidates(scenarios, out_dir=tmp_path)
    assert load_scenarios(None, path) == [] and "skip 2" in capsys.readouterr().out  # 사람이 채우기 전에는 돌리지 않는다
    spec = yaml.safe_load(path.read_text(encoding="utf-8"))
    sc = spec["scenarios"][0]
    del sc["needs_review"]
    sc["turns"][-1].update(route=["db"], answer_contains=["78.12"])
    path.write_text(yaml.safe_dump(spec, allow_unicode=True, sort_keys=False), encoding="utf-8")
    ready = load_scenarios(None, path)
    assert [s["id"] for s in ready] == [sc["id"]]


def test_grader_ignores_observed_fields():
    """관찰값이 정답 노릇을 하지 않는다 — 초안 그대로는 채점 항목이 없다."""
    t = {"user": "q", "observed_route": ["db"], "observed_answer": "78.1%"}
    r = grade_turn(t, {"answer": "전혀 다른 답", "steps": []}, set())
    assert r["checks"] == {} and r["passed"]
