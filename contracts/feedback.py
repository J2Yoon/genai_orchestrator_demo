"""답변 평가 👍/👎 (T2, docs/feedback_plan.md) — 저장은 질의응답 기록과 같은 DB (T3, docs/qa_store_plan.md).

- qa_feedback 표: 답(trace) 하나에 평가 하나, 다시 누르면 덮어쓰기. 질문·답은 qa_turn에 있어 trace로 바로 이어진다.
- 본인 답에만: 그 턴의 사용자(qa_turn.user_id → 없으면 취소·결과 기록의 owner)와 같아야 한다.
- LLM을 부르지 않고 agent 동작에 영향이 없다.
"""
from contracts import cancel, progress, qa_store, results

RATINGS = ("up", "down")
REASONS = {
    "wrong_fact": "숫자·사실이 틀림",
    "off_topic": "질문과 다른 답",
    "weak_evidence": "근거가 부족함",
    "slow": "너무 느림",
    "other": "기타",
}
MAX_COMMENT = 300


class FeedbackError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def owner(trace_id: str) -> str | None:
    """요청한 사용자 — 질의응답 기록 → 취소용 owner → 결과 기록(M-4) 순."""
    t = qa_store.turn(trace_id)
    if t and t.get("user_id"):
        return t["user_id"]
    o = cancel.owner_of(trace_id)
    if o:
        return o
    return (results.read(trace_id) or {}).get("user_id")


def record(trace_id: str, user_id: str | None, rating: str, reasons: list[str] | None = None,
           comment: str = "", dept: str | None = None) -> dict:
    """검증 후 저장(덮어쓰기). 잘못되면 FeedbackError(400/403/404). dept는 qa_turn에 있어 따로 저장하지 않는다."""
    if progress.path_for(trace_id) is None:
        raise FeedbackError(400, "잘못된 요청 번호")
    if rating not in RATINGS:
        raise FeedbackError(400, "평가는 up 또는 down")
    reasons = list(dict.fromkeys(reasons or []))
    bad = [r for r in reasons if r not in REASONS]
    if bad:
        raise FeedbackError(400, f"알 수 없는 이유: {', '.join(bad)}")
    o = owner(trace_id)
    if o is None:
        raise FeedbackError(404, "평가할 답을 찾지 못했습니다")
    if not user_id or o != user_id:
        raise FeedbackError(403, "본인이 받은 답만 평가할 수 있습니다")
    rec = {"trace_id": trace_id, "user_id": user_id, "rating": rating,
           "reasons": reasons if rating == "down" else [],
           "comment": " ".join(str(comment or "").split())[:MAX_COMMENT] if rating == "down" else ""}
    qa_store.set_feedback(trace_id, user_id, rec["rating"], rec["reasons"], rec["comment"])
    return rec


def latest(trace_id: str) -> dict | None:
    """그 답의 평가 (화면이 이미 누른 값을 다시 보이게)."""
    r = qa_store.get_feedback(trace_id)
    return None if r is None else {k: r.get(k) for k in ("rating", "reasons", "comment")}
