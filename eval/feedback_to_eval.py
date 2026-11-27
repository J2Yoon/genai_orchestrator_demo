"""👎 받은 질문 → 평가 문항 **초안** (docs/feedback_to_eval_plan.md). LLM 없음.

사용: .venv\\Scripts\\python -m eval.feedback_to_eval --days 7        (--days 0 = 전체)
결과: shared/eval_candidates/feedback_YYYYMMDD_HHMMSS.yaml  — eval/main_eval.yaml과 같은 형식 + 출처

그다음은 **사람**이 한다:
  1. 평가할 만한 질문인지 본다 (아니면 그 문항을 지운다)
  2. 기대 경로(route)와 정답(answer_contains — SQL로 직접 구한 값)을 채우고 needs_review 줄을 지운다
  3. python -m eval.run_main_eval --file <초안>  으로 돌려 본다
  4. eval/main_eval.yaml 에 옮긴다 (source.trace_id는 남긴다)
자동으로 평가셋에 넣지 않는다. observed_* 는 그때의 관찰값이지 정답이 아니다(채점기가 읽지 않는다).
"""
import argparse
from datetime import datetime
from pathlib import Path

import yaml

from contracts.config import get_settings
from contracts.feedback import REASONS
from contracts.qa_store import feedback_rows, session_context

HERE = Path(__file__).resolve().parent
MAIN_EVAL = HERE / "main_eval.yaml"


def candidates_dir() -> Path:
    return get_settings().shared_dir / "eval_candidates"  # 실제 사용자 질문이 들어가므로 커밋되지 않는 폴더


def _trace_ids(path: Path) -> set[str]:
    try:
        spec = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return set()
    return {str((s.get("source") or {}).get("trace_id")) for s in spec.get("scenarios", []) if (s.get("source") or {}).get("trace_id")}


def seen_trace_ids(extra_dir: Path | None = None) -> set[str]:
    """이미 평가셋이나 초안에 들어간 요청 번호 — 다시 만들지 않는다."""
    seen = _trace_ids(MAIN_EVAL)
    d = extra_dir or candidates_dir()
    if d.is_dir():
        for p in d.glob("*.yaml"):
            seen |= _trace_ids(p)
    return seen


def _one_line(text, limit: int) -> str:
    t = " ".join(str(text or "").split())
    return t[:limit] + ("…" if len(t) > limit else "")


def build_candidates(days: int = 7, seen: set[str] | None = None) -> tuple[list[dict], dict]:
    """반환: (초안 시나리오 목록, 통계 {down, made, skipped_seen, skipped_no_question})."""
    seen = set(seen or ())
    stats = {"down": 0, "made": 0, "skipped_seen": 0, "skipped_no_question": 0}
    out = []
    for r in reversed(feedback_rows(days)):  # 오래된 것부터
        if r["rating"] != "down":
            continue
        stats["down"] += 1
        tid = r["trace_id"]
        if tid in seen:
            stats["skipped_seen"] += 1
            continue
        if not str(r.get("question") or "").strip():  # 질의응답 기록이 없다(보관 기간 지남 등) — 재현할 수 없다
            stats["skipped_no_question"] += 1
            continue
        turns = [{"user": c["question"]} for c in session_context(tid) if str(c.get("question") or "").strip()]  # 맥락 (채점 없음)
        turns.append({"user": r["question"], "observed_route": list(r.get("route") or []),
                      "observed_answer": _one_line(r.get("answer"), 300)})
        out.append({
            "id": "FB-" + tid.replace("tr-", "")[:8],
            "needs_review": True,
            "source": {"trace_id": tid, "rated_at": f"{r['updated_at']:%Y-%m-%d %H:%M}", "dept": r.get("dept"),
                       "reasons": [REASONS.get(x, x) for x in r.get("reasons") or []], "comment": _one_line(r.get("comment"), 200)},
            "turns": turns,
        })
        seen.add(tid)
        stats["made"] += 1
    return out, stats


HEADER = """# 평가 문항 초안 — 👎 받은 질문에서 만듦 ({now}). eval/main_eval.yaml과 같은 형식.
# 문항마다 사람이 할 일:
#   1. 평가할 만한 질문이 아니면 문항을 지운다
#   2. 마지막 턴에 route(기대 경로)와 answer_contains(SQL로 직접 구한 정답)를 적는다 — 필드 설명은 eval/main_eval.yaml 위쪽 주석
#   3. needs_review 줄을 지운다 (남아 있으면 러너가 건너뛴다)
#   4. python -m eval.run_main_eval --file <이 파일>  로 확인한 뒤 eval/main_eval.yaml 로 옮긴다 (source는 남긴다)
# observed_route / observed_answer 는 그때의 관찰값이다. 정답이 아니다.
"""


def write_candidates(scenarios: list[dict], out_dir: Path | None = None, today: str = "2026-11-24") -> Path:
    d = out_dir or candidates_dir()
    d.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    path = d / f"feedback_{now:%Y%m%d_%H%M%S}.yaml"
    body = yaml.safe_dump({"version": 1, "today": today, "scenarios": scenarios}, allow_unicode=True, sort_keys=False, width=1000)
    path.write_text(HEADER.format(now=f"{now:%Y-%m-%d %H:%M}") + body, encoding="utf-8")
    return path


def main() -> None:
    ap = argparse.ArgumentParser(description="👎 받은 질문 → 평가 문항 초안")
    ap.add_argument("--days", type=int, default=7, help="0이면 전체 기간")
    args = ap.parse_args()
    scenarios, st = build_candidates(args.days, seen_trace_ids())
    print(f"down {st['down']} / made {st['made']} / already seen {st['skipped_seen']} / no question record {st['skipped_no_question']}")
    if scenarios:
        print(f"-> {write_candidates(scenarios)}")


if __name__ == "__main__":
    main()
