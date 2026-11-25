"""DB agent 평가 실행기 (D0).

사용:
  .venv\\Scripts\\python -m eval.run_db_eval                # 전 문항 1회
  .venv\\Scripts\\python -m eval.run_db_eval --repeat 3     # 3회 반복(편차 측정)
  .venv\\Scripts\\python -m eval.run_db_eval --only E01,M02 --label baseline

전제: DB agent가 떠 있어야 한다 (DB_AGENT_URL, 기본 127.0.0.1:3701).
결과: eval/results/db_{label}_{시각}.json + 콘솔 요약

지표 (원본 performance-plan 작업 0):
  결과 정확도 / 실행 성공률 / 올바른 거부율 / 평균 재시도 / 응답 시간 p50·p95 / 요청당 LLM 호출·토큰 / 일관성
  재시도·LLM 호출·토큰은 DB agent가 shared/logs/db.jsonl에 남기는 "summary" 이벤트에서 읽는다(없으면 비움).
"""
import argparse
import json
import sqlite3
import statistics
import time
from datetime import datetime
from pathlib import Path

import httpx
import pandas as pd
import yaml

from contracts.config import TIMEOUTS, get_settings
from contracts.schemas import AgentRequest, AgentResponse
from eval.compare import extract_frame, match

HERE = Path(__file__).resolve().parent


def load_items(only: set[str] | None) -> list[dict]:
    spec = yaml.safe_load((HERE / "db_eval.yaml").read_text(encoding="utf-8"))
    return [it for it in spec["items"] if not only or it["id"] in only]


def gold_frame(sql: str) -> pd.DataFrame:
    con = sqlite3.connect(f"file:{get_settings().fab_db_path}?mode=ro", uri=True)
    try:
        return pd.read_sql_query(sql, con)
    finally:
        con.close()


def invoke(question: str, trace_id: str) -> tuple[AgentResponse, float]:
    req = AgentRequest(task=question, trace_id=trace_id, depth=1)
    started = time.perf_counter()
    try:
        r = httpx.post(get_settings().agent_url("db") + "/v1/invoke", json=req.model_dump(), timeout=TIMEOUTS["db"])
        r.raise_for_status()
        resp = AgentResponse.model_validate(r.json())
    except httpx.HTTPError as e:
        resp = AgentResponse.fail(f"호출 실패: {e}")
    return resp, time.perf_counter() - started


def read_summaries() -> dict[str, dict]:
    """trace_id → DB agent의 summary 로그 (attempts, llm_calls, input_tokens, output_tokens)."""
    path = get_settings().shared_dir / "logs" / "db.jsonl"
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


def grade(item: dict, resp: AgentResponse) -> tuple[str, str]:
    """반환: (판정, 사유). 판정 = correct / wrong / exec_fail / refused_ok / refused_wrong"""
    expected_kind = item.get("expected_error_kind")
    if expected_kind:
        if resp.status == "error" and resp.error_kind == expected_kind:
            return "refused_ok", resp.error or ""
        return "refused_wrong", f"기대 {expected_kind}, 실제 {resp.status}/{resp.error_kind}"
    if resp.status == "error":
        return "exec_fail", f"{resp.error_kind}: {resp.error}"
    got = extract_frame(resp)
    if got is None:
        return "wrong", "응답에서 결과 표를 찾지 못함 (```csv 블록 또는 result 산출물 필요)"
    gold = gold_frame(item["gold_sql"])
    if item.get("match_columns"):
        gold = gold.iloc[:, item["match_columns"]]
    ok, why = match(gold, got, ordered=item.get("ordered", False))
    return ("correct" if ok else "wrong"), why


def pct(n: int, d: int) -> float | None:
    return round(100.0 * n / d, 1) if d else None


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
            tid = f"ev-{stamp}-{it['id']}-{rep}"
            resp, sec = invoke(it["question"], tid)
            verdict, why = grade(it, resp)
            rows.append({"id": it["id"], "level": it["level"], "rep": rep, "trace_id": tid,
                         "verdict": verdict, "reason": why, "seconds": round(sec, 2)})
            print(f"[{rep}] {it['id']:<4} {verdict:<13} {sec:5.1f}s  {why[:80]}")

    summaries = read_summaries()
    for r in rows:
        s = summaries.get(r["trace_id"], {})
        r.update({k: s.get(k) for k in ("attempts", "llm_calls", "input_tokens", "output_tokens")})

    answerable = [r for r in rows if r["level"] != "reject"]
    rejects = [r for r in rows if r["level"] == "reject"]
    secs = sorted(r["seconds"] for r in rows)

    def avg(key: str) -> float | None:
        vals = [r[key] for r in rows if r.get(key) is not None]
        return round(statistics.mean(vals), 2) if vals else None

    by_id: dict[str, set[str]] = {}
    for r in rows:
        by_id.setdefault(r["id"], set()).add(r["verdict"])
    metrics = {
        "accuracy_pct": pct(sum(r["verdict"] == "correct" for r in answerable), len(answerable)),
        "exec_success_pct": pct(sum(r["verdict"] != "exec_fail" for r in answerable), len(answerable)),
        "correct_refusal_pct": pct(sum(r["verdict"] == "refused_ok" for r in rejects), len(rejects)),
        "avg_retries": avg("attempts"),
        "latency_p50_s": round(statistics.median(secs), 2) if secs else None,
        "latency_p95_s": round(secs[min(len(secs) - 1, int(len(secs) * 0.95))], 2) if secs else None,
        "avg_llm_calls": avg("llm_calls"),
        "avg_input_tokens": avg("input_tokens"),
        "avg_output_tokens": avg("output_tokens"),
        "consistency_pct": pct(sum(len(v) == 1 for v in by_id.values()), len(by_id)) if args.repeat > 1 else None,
    }
    by_level = {}
    for lv in ("easy", "medium", "hard", "reject"):
        lr = [r for r in rows if r["level"] == lv]
        ok = sum(r["verdict"] in ("correct", "refused_ok") for r in lr)
        by_level[lv] = f"{ok}/{len(lr)}"

    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"db_{args.label}_{stamp}.json"
    out.write_text(json.dumps({"label": args.label, "repeat": args.repeat, "metrics": metrics,
                               "by_level": by_level, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n== 요약 ==")
    for k, v in metrics.items():
        print(f"{k:<22} {v}")
    print("by_level              ", by_level)
    print(f"-> {out}")


if __name__ == "__main__":
    main()
