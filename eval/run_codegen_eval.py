"""코드 생성 agent 평가 실행기 (G0).

사용:
  .venv\\Scripts\\python -m eval.run_codegen_eval [--only G-D1,G-M1] [--label baseline] [--repeat 1]

전제: 코드 생성 agent(:3703)와 DB agent(:3701) 실행 중, GoogleTest 캐시 준비(setup_deps),
      G-D1의 분석 결과 tr-demo-a1 준비(python -m mocks.server prepare — 실행기가 자동으로 확인).
결과: eval/results/codegen_{label}_{시각}.json
"""
import argparse
import json
import time
from datetime import datetime
from pathlib import Path

import httpx
import yaml

from contracts import store
from contracts.config import TIMEOUTS, get_settings
from contracts.schemas import AgentRequest, AgentResponse
from eval.codegen_grade import grade, load_artifact, summarize

HERE = Path(__file__).resolve().parent


def load_items(only: set[str] | None) -> list[dict]:
    spec = yaml.safe_load((HERE / "codegen_eval.yaml").read_text(encoding="utf-8"))
    return [it for it in spec["items"] if not only or it["id"] in only]


def ensure_fixtures(items: list[dict]) -> None:
    refs = {r for it in items for r in it.get("refs", [])}
    missing = []
    for r in refs:
        try:
            store.load_analysis(r)
        except store.StoreError:
            missing.append(r)
    if missing:
        from mocks.server import prepare_fixtures
        prepare_fixtures()


def invoke(item: dict, trace_id: str) -> tuple[AgentResponse, float]:
    req = AgentRequest(task=item["task"], trace_id=trace_id, depth=1, input_refs=item.get("refs", []))
    t0 = time.perf_counter()
    try:
        r = httpx.post(get_settings().agent_url("codegen") + "/v1/invoke", json=req.model_dump(),
                       timeout=TIMEOUTS["codegen"] + 15)
        r.raise_for_status()
        resp = AgentResponse.model_validate(r.json())
    except httpx.HTTPError as e:
        resp = AgentResponse.fail(f"호출 실패: {e}")
    return resp, time.perf_counter() - t0


def read_summaries() -> dict[str, dict]:
    path = get_settings().shared_dir / "logs" / "codegen.jsonl"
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
    ensure_fixtures(items)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    rows = []
    for rep in range(args.repeat):
        for it in items:
            tid = f"eg-{stamp}-{it['id']}-{rep}"
            resp, sec = invoke(it, tid)
            meta, files = load_artifact(resp)
            summ = read_summaries().get(tid, {})
            g = grade(it, resp, meta, files, summ)
            rows.append({"id": it["id"], "kind": it["kind_of_item"], "rep": rep, "trace_id": tid, "passed": g["passed"],
                         "checks": g["checks"], "fails": g["fails"], "seconds": round(sec, 1),
                         "fix_attempts": (meta or {}).get("build", {}).get("fix_attempts"),
                         "db_calls": summ.get("db_calls"), "meta": meta,
                         "result": (resp.result or resp.error or "")[:2000]})
            mark = "PASS" if g["passed"] else "FAIL"
            print(f"[{rep}] {it['id']:<5} {mark} {sec:6.1f}s {'; '.join(g['fails'])[:160]}", flush=True)

    metrics = summarize(rows)
    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"codegen_{args.label}_{stamp}.json"
    out.write_text(json.dumps({"label": args.label, "metrics": metrics, "rows": rows}, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    print("\n== 요약 ==")
    for k, v in metrics.items():
        print(f"{k:<18} {v}")
    print(f"-> {out}")


if __name__ == "__main__":
    main()
