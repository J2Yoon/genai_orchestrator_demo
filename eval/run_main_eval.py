"""Main agent 평가 실행기 (M0).

사용:
  .venv\\Scripts\\python -m eval.run_main_eval                      # 전 시나리오 1회
  .venv\\Scripts\\python -m eval.run_main_eval --only S1,D01 --label baseline --repeat 2

전제: Main(:3700 /chat)과 하위 agent(DB 실제, 분석·codegen mock 또는 실제)가 떠 있어야 한다.
결과: eval/results/main_{label}_{시각}.json + 콘솔 요약
"""
import argparse
import json
import time
import uuid
from datetime import datetime
from pathlib import Path

import httpx
import yaml

from contracts.config import TIMEOUTS, get_settings
from eval.main_grade import grade_turn, summarize

HERE = Path(__file__).resolve().parent


def load_scenarios(only: set[str] | None, path: Path | None = None) -> list[dict]:
    """path: 다른 문항 파일(예: 👎에서 만든 초안, docs/feedback_to_eval_plan.md). 사람이 아직 안 채운 문항(needs_review)은 뺀다."""
    spec = yaml.safe_load((path or HERE / "main_eval.yaml").read_text(encoding="utf-8"))
    picked = [s for s in spec["scenarios"] if not only or s["id"] in only]
    ready = [s for s in picked if not s.get("needs_review")]
    if len(ready) < len(picked):
        print(f"skip {len(picked) - len(ready)} scenario(s) with needs_review")
    return ready


def chat(message: str, session_id: str) -> tuple[dict, float]:
    started = time.perf_counter()
    try:
        r = httpx.post(get_settings().agent_url("main") + "/chat",
                       json={"message": message, "session_id": session_id}, timeout=TIMEOUTS["main"])
        r.raise_for_status()
        data = r.json()
    except httpx.HTTPError as e:
        data = {"trace_id": "-", "answer": f"[호출 실패] {e}", "steps": [], "artifacts": []}
    return data, time.perf_counter() - started


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--only", default="")
    ap.add_argument("--label", default="run")
    ap.add_argument("--file", default="", help="다른 문항 파일 (기본: eval/main_eval.yaml)")
    args = ap.parse_args()

    scenarios = load_scenarios(set(args.only.split(",")) if args.only else None, Path(args.file) if args.file else None)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    rows = []
    for rep in range(args.repeat):
        for sc in scenarios:
            session_id = f"ev-{sc['id']}-{rep}-{uuid.uuid4().hex[:6]}"
            known_ids: set[str] = set()
            known_nums: set[float] = set()
            for ti, turn in enumerate(sc["turns"]):
                resp, sec = chat(turn["user"], session_id)
                g = grade_turn(turn, resp, known_ids, known_nums)
                rows.append({
                    "scenario": sc["id"], "turn": ti, "rep": rep, "trace_id": resp.get("trace_id"),
                    "user": turn["user"], "route": g["route"], "checks": g["checks"], "fails": g["fails"],
                    "passed": g["passed"], "seconds": round(sec, 2), "answer": (resp.get("answer") or "")[:1500],
                    "tasks": [{"agent": s.get("agent"), "task": s.get("task"), "refs": s.get("refs"),
                               "status": s.get("status")} for s in resp.get("steps") or []],
                })
                mark = "PASS" if g["passed"] else "FAIL"
                print(f"[{rep}] {sc['id']:<4} t{ti} {mark} {sec:6.1f}s route={g['route']} {'; '.join(g['fails'])[:140]}")

    metrics = summarize(rows)
    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"main_{args.label}_{stamp}.json"
    out.write_text(json.dumps({"label": args.label, "repeat": args.repeat, "metrics": metrics, "rows": rows},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n== 요약 ==")
    for k, v in metrics.items():
        print(f"{k:<20} {v}")
    print(f"-> {out}")


if __name__ == "__main__":
    main()
