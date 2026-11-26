"""T2 답변 평가 👍/👎 (LLM 없음) — docs/feedback_plan.md."""
import time

import pytest
from fastapi.testclient import TestClient

from contracts import cancel, feedback, results

T = "tr-00000000f1"


def _owned(trace=T, user="proc01"):
    cancel.register_owner(trace, user)


def test_record_validates_and_keeps_last():
    _owned()
    with pytest.raises(feedback.FeedbackError) as e:
        feedback.record(T, "circuit01", "up")
    assert e.value.status == 403
    with pytest.raises(feedback.FeedbackError) as e:
        feedback.record("tr-00000000f9", "proc01", "up")
    assert e.value.status == 404
    for bad in [("meh", []), ("down", ["nope"])]:
        with pytest.raises(feedback.FeedbackError) as e:
            feedback.record(T, "proc01", *bad)
        assert e.value.status == 400
    with pytest.raises(feedback.FeedbackError):
        feedback.record("../x", "proc01", "up")

    feedback.record(T, "proc01", "up", ["slow"], "무시됨")
    assert feedback.latest(T) == {"rating": "up", "reasons": [], "comment": ""}  # 👍에는 이유·의견을 남기지 않음
    feedback.record(T, "proc01", "down", ["wrong_fact", "wrong_fact", "slow"], "  수율이\n다릅니다 " + "x" * 400)
    last = feedback.latest(T)
    assert last["rating"] == "down" and last["reasons"] == ["wrong_fact", "slow"]
    assert last["comment"].startswith("수율이 다릅니다") and len(last["comment"]) == feedback.MAX_COMMENT


def test_owner_falls_back_to_result_record():
    results.write("tr-00000000f2", {"status": "done", "user_id": "proc01"})
    assert feedback.owner("tr-00000000f2") == "proc01"


def test_web_api_and_result_shows_feedback():
    from web.app import app
    c = TestClient(app)
    _owned("tr-00000000f3")
    results.write("tr-00000000f3", {"status": "done", "user_id": "proc01", "result": {"trace_id": "tr-00000000f3", "answer": "답"}})
    assert c.post("/api/feedback/tr-00000000f3", json={"user_id": "circuit01", "rating": "up"}).status_code == 403
    r = c.post("/api/feedback/tr-00000000f3", json={"user_id": "proc01", "rating": "down", "reasons": ["off_topic"]})
    assert r.status_code == 200 and r.json()["reasons"] == ["off_topic"]
    res = c.post("/api/result/tr-00000000f3", json={"user_id": "proc01"}).json()
    assert res["result"]["feedback"]["rating"] == "down"
    assert "wrong_fact" in c.get("/api/feedback/reasons").json()


def test_review_report_lists_downs_with_question():
    from contracts import qa_store
    from eval.feedback_review import build_report
    for t, q, ans, route in [("tr-00000000f4", "LT1120 수율", "91.34%", ["db"]),
                             ("tr-00000000f5", "지난주 원인", "ETCH-02 CH-B", ["analysis"])]:
        qa_store.start_turn(t, "s-f", "proc01", "공정설계", q)
        qa_store.finish_turn(t, answer=ans, status="ok", route=route)
    feedback.record("tr-00000000f4", "proc01", "up")
    feedback.record("tr-00000000f5", "proc01", "down", ["weak_evidence"], "근거 문서가 없어요")
    md = build_report(7)
    assert "👍 1 · 👎 1" in md
    assert "| analysis | 0 | 1 |" in md and "| db | 1 | 0 |" in md
    assert "근거가 부족함: 1" in md
    downs = md.split("## 👎 목록")[1]
    assert "지난주 원인" in downs and "근거 문서가 없어요" in downs and "LT1120 수율" not in downs and "공정설계" in downs
    # 로그를 지워도 DB만으로 나온다 (로그 보관 14일과 무관)
    import shutil

    from contracts.log_utils import logs_dir
    shutil.rmtree(logs_dir(), ignore_errors=True)
    assert "근거 문서가 없어요" in build_report(0)


def test_review_empty():
    from eval.feedback_review import build_report
    assert "평가가 없습니다" in build_report(7)
