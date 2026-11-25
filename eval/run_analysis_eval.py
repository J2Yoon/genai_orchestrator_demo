"""분석 agent 평가 실행기 (A0).

사용:
  .venv\\Scripts\\python -m eval.run_analysis_eval                       # 전 문항 1회
  .venv\\Scripts\\python -m eval.run_analysis_eval --only P1,D1 --label baseline

전제: 분석 agent(:3702)와 DB agent(:3701, 실제)가 떠 있어야 한다. 문항당 최대 5분.
결과: eval/results/analysis_{label}_{시각}.json + 콘솔 요약
"""
import argparse
import json
import time
from datetime import datetime
from pathlib import Path

import httpx
import yaml

from contracts.config import TIMEOUTS, get_settings
from contracts.schemas import AgentRequest, AgentResponse
from eval.analysis_grade import grade, load_record, summarize

HERE = Path(__file__).resolve().parent


def load_items(only: set[str] | None) -> list[dict]:
    spec = yaml.safe_load((HERE / "analysis_eval.yaml").read_text(encoding="utf-8"))
    return [it for it in spec["items"] if not only or it["id"] in only]


def invoke(task: str, trace_id: str) -> tuple[AgentResponse, float]:
    req = AgentRequest(task=task, trace_id=trace_id, depth=1)
    started = time.perf_counter()
    try:
        r = httpx.post(get_settings().agent_url("analysis") + "/v1/invoke", json=req.model_dump(),
                       timeout=TIMEOUTS["analysis"] + 15)
        r.raise_for_status()
        resp = AgentResponse.model_validate(r.json())
    except httpx.HTTPError as e:
        resp = AgentResponse.fail(f"호출 실패: {e}")
    return resp, time.perf_counter() - started


def read_summaries() -> dict[str, dict]:
    path = get_settings().shared_dir / "logs" / "analysis.jsonl"
    out: dict[str, dict] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("event") == "summary" and "trace_id" in rec:
                out[rec["trace_id"]] = rec
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--only", default="")
    ap.add_argument("--label", default="run")
    args = ap.parse_args()

    items = load_items(set(args.only.split(",")) if args.only else None)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    rows = []
    for rep in range(args.repeat):
        for it in items:
            tid = f"ea-{stamp}-{it['id']}-{rep}"
            resp, sec = invoke(it["task"], tid)
            summ = read_summaries().get(tid, {})
            rec = load_record(resp)
            g = grade(it, resp, rec, summ)
            rows.append({
                "id": it["id"], "kind": it["kind"], "rep": rep, "trace_id": tid, "passed": g["passed"],
                "checks": g["checks"], "fails": g["fails"], "seconds": round(sec, 1),
                "db_calls": summ.get("db_calls"), "skill": summ.get("skill"),
                "record": rec.model_dump(by_alias=True) if rec else None,
                "result": (resp.result or resp.error or "")[:3000],
            })
            mark = "PASS" if g["passed"] else "FAIL"
            print(f"[{rep}] {it['id']:<3} {mark} {sec:6.1f}s db={summ.get('db_calls')} {'; '.join(g['fails'])[:150]}")

    metrics = summarize(rows)
    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"analysis_{args.label}_{stamp}.json"
    out.write_text(json.dumps({"label": args.label, "repeat": args.repeat, "metrics": metrics, "rows": rows},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n== 요약 ==")
    for k, v in metrics.items():
        print(f"{k:<16} {v}")
    print(f"-> {out}")


if __name__ == "__main__":
    main()
