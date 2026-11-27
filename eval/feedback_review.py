"""👎 모아 보기 (T2) — 질의응답 기록 DB(T3)에서 평가 + 질문·답·경로를 한 번에 조회해 md로. LLM 없음.

사용: .venv\\Scripts\\python -m eval.feedback_review --days 7 > docs\\feedback_YYYYMMDD.md   (--days 0 = 전체)
여기서 버그 기록(docs/bug_log.md)·평가셋 후보를 **사람이** 고른다 — 자동으로 평가셋에 넣지 않는다.
평가 문항 초안이 필요하면: python -m eval.feedback_to_eval (👎 받은 질문을 평가셋 형식으로, 정답 칸은 비워서)
"""
import argparse
import sys
from collections import Counter, defaultdict
from datetime import datetime

from contracts.feedback import REASONS
from contracts.qa_store import feedback_rows


def _cell(text: str, limit: int) -> str:
    t = " ".join(str(text or "").split()).replace("|", "\\|")
    return t[:limit] + ("…" if len(t) > limit else "")


def _route(r: dict) -> str:
    return " → ".join(dict.fromkeys(r.get("route") or [])) or "(직접 답)"


def build_report(days: int = 7) -> str:
    rows = feedback_rows(days)
    period = f"최근 {days}일" if days else "전체 기간"
    lines = [f"# 답변 평가 모아 보기 — {period} ({datetime.now():%Y-%m-%d %H:%M})", ""]
    if not rows:
        return "\n".join(lines + ["평가가 없습니다."]) + "\n"

    ups = sum(1 for r in rows if r["rating"] == "up")
    lines += [f"- 평가한 답: {len(rows)}건 · 👍 {ups} · 👎 {len(rows) - ups}", ""]

    by_route: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        by_route[_route(r)][r["rating"]] += 1
    lines += ["## 경로별", "", "| 경로 | 👍 | 👎 |", "|---|---|---|"]
    for route, c in sorted(by_route.items(), key=lambda x: -x[1]["down"]):
        lines.append(f"| {route} | {c['up']} | {c['down']} |")

    reasons = Counter(x for r in rows if r["rating"] == "down" for x in r.get("reasons") or [])
    if reasons:
        lines += ["", "## 👎 이유", ""] + [f"- {REASONS.get(k, k)}: {n}" for k, n in reasons.most_common()]

    lines += ["", "## 👎 목록 (최근 순, 시각은 UTC)", "",
              "| 시각 | trace | 부서 | 질문 | 답 앞부분 | 경로 | 이유 | 의견 |", "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if r["rating"] != "down":
            continue
        lines.append("| " + " | ".join([
            f"{r['updated_at']:%m-%d %H:%M}", r["trace_id"], r.get("dept") or "-",
            _cell(r.get("question") or "(기록 없음)", 60), _cell(r.get("answer"), 80), _route(r),
            ", ".join(REASONS.get(x, x) for x in r.get("reasons") or []) or "-", _cell(r.get("comment"), 60),
        ]) + " |")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description="👎 모아 보기")
    ap.add_argument("--days", type=int, default=7, help="0이면 전체 기간")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # Windows 콘솔(cp949)에서도 깨지지 않게 — 파일로 받을 것
    sys.stdout.write(build_report(args.days))


if __name__ == "__main__":
    main()
