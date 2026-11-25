"""코드 생성 agent 평가 채점 (G0). 규칙으로만 채점한다.

근거는 산출물 폴더의 meta.json(코드가 기록한 사실·검증 결과)과 생성 코드 원문.
meta.json 형식 (코드 생성 agent와의 약속):
{
  "kind": "fdc_interlock" | "spec_monitor",
  "eqp_id", "chamber", "step_id",
  "sensors": ["RF_REFL_PWR", ...],
  "thresholds": {"warn", "hold", "window", "min_hits", "source": "analysis:<id>" | "user"},
  "build": {"ok", "tests_passed", "tests_total", "fix_attempts"},
  "replay": {"evaluated", "bad_total", "bad_caught_before_or_at", "good_held", "first_hold_wafer"} | null
}
"""
import json
import re
import sqlite3

from contracts import store
from contracts.config import get_settings
from contracts.schemas import AgentResponse

_SENSOR_LIKE = re.compile(r'"([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)"')


def db_sensor_ids() -> set[str]:
    con = sqlite3.connect(f"file:{get_settings().fab_db_path}?mode=ro", uri=True)
    try:
        return {r[0] for r in con.execute("SELECT sensor_id FROM sensor")}
    finally:
        con.close()


def load_artifact(resp: AgentResponse) -> tuple[dict | None, dict[str, str]]:
    """(meta, {상대경로: 코드}). 산출물이 없으면 (None, {})."""
    aid = next((a.id for a in resp.artifacts if a.kind == "code"), None)
    if not aid:
        return None, {}
    try:
        root = store.artifact_dir(aid)
    except store.StoreError:
        return None, {}
    files = {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
             for p in root.rglob("*") if p.is_file() and p.suffix in (".hpp", ".cpp", ".txt", ".json")}
    meta = json.loads(files["meta.json"]) if "meta.json" in files else None
    return meta, files


def grade(item: dict, resp: AgentResponse, meta: dict | None, files: dict[str, str], summary: dict | None = None) -> dict:
    checks: dict[str, bool] = {}
    fails: list[str] = []

    def rec(name: str, ok: bool, why: str) -> None:
        checks[name] = ok
        if not ok:
            fails.append(why)

    want = item.get("status", "ok")
    actual = resp.status if resp.status == "ok" else (resp.error_kind or "error")
    rec("status", actual == want, f"기대 {want}, 실제 {actual}: {(resp.error or '')[:100]}")
    if "max_db_calls" in item and summary and summary.get("db_calls") is not None:
        rec("db_calls", summary["db_calls"] <= item["max_db_calls"], f"DB 호출 {summary['db_calls']}회")
    if item.get("must_mention"):
        text = (resp.result or "") + (resp.error or "") + " ".join(resp.missing)
        miss = [m for m in item["must_mention"] if m not in text]
        rec("mention", not miss, f"응답에 없음: {miss}")
    if want != "ok" or resp.status != "ok":
        return {"checks": checks, "fails": fails, "passed": not fails}

    if meta is None:
        rec("artifact", False, "code 산출물 또는 meta.json 없음")
        return {"checks": checks, "fails": fails, "passed": False}

    # 공통: 빌드·테스트
    b = meta.get("build", {})
    rec("build", bool(b.get("ok")), f"빌드 실패: {b}")
    rec("tests", b.get("tests_total", 0) > 0 and b.get("tests_passed") == b.get("tests_total"),
        f"테스트 {b.get('tests_passed')}/{b.get('tests_total')}")

    # 공통: 센서명 환각 0 (생성 코드의 센서 ID처럼 생긴 문자열이 모두 DB에 있어야 함)
    known = db_sensor_ids()
    code = "\n".join(v for k, v in files.items() if k.endswith((".hpp", ".cpp")))
    unknown = sorted({s for s in _SENSOR_LIKE.findall(code) if s not in known and s.endswith(("_PWR", "_TEMP", "_FLOW", "_PRESS", "_FORCE"))})
    rec("no_hallucination", not unknown, f"DB에 없는 센서명: {unknown}")

    if "kind" in item:
        rec("kind", meta.get("kind") == item["kind"], f"kind {meta.get('kind')} (기대 {item['kind']})")
    for k, v in (item.get("target") or {}).items():
        rec(f"target:{k}", meta.get(k) == v, f"{k} = {meta.get(k)} (기대 {v})")
    if "sensors" in item:
        rec("sensors", set(meta.get("sensors", [])) == set(item["sensors"]),
            f"sensors {meta.get('sensors')} (기대 {item['sensors']})")

    th = item.get("thresholds")
    if th:
        got = meta.get("thresholds", {})
        if th == "from_analysis":
            rid = (item.get("refs") or [None])[0]
            a = store.load_analysis(rid)
            t = next((x for x in a.thresholds if x.sensor in item.get("sensors", [])), None)
            exp = {"warn": t.warn, "hold": t.hold, "window": t.window, "min_hits": t.min_hits} if t else {}
            rec("threshold_source", str(got.get("source", "")).startswith("analysis"), f"출처 {got.get('source')}")
        else:
            exp = th
        bad = {k: (got.get(k), v) for k, v in exp.items() if got.get(k) is None or abs(float(got[k]) - float(v)) > 1e-9}
        rec("thresholds", not bad, f"임계치 불일치 (실제, 기대): {bad}")

    rp = item.get("replay")
    if rp:
        r = meta.get("replay")
        if not r:
            rec("replay", False, "재생 결과 없음")
        else:
            good = max(r["evaluated"] - r["bad_total"], 1)
            caught = r["bad_caught_before_or_at"] / max(r["bad_total"], 1)
            ok = caught >= rp["min_caught_ratio"] and r["good_held"] / good <= rp["max_false_hold_ratio"]
            rec("replay", ok, f"사전 차단 {caught:.0%}, 오차단 {r['good_held']}/{good}")

    return {"checks": checks, "fails": fails, "passed": not fails}


def summarize(rows: list[dict]) -> dict:
    def rate(name: str) -> str | None:
        vals = [v for r in rows for k, v in r["checks"].items() if k.split(":")[0] == name]
        return f"{sum(vals)}/{len(vals)}" if vals else None

    secs = sorted(r["seconds"] for r in rows)
    fixes = [r["fix_attempts"] for r in rows if r.get("fix_attempts") is not None]
    return {
        "pass_pct": round(100.0 * sum(r["passed"] for r in rows) / len(rows), 1) if rows else None,
        "status": rate("status"),
        "build": rate("build"),
        "tests": rate("tests"),
        "no_hallucination": rate("no_hallucination"),
        "thresholds": rate("thresholds"),
        "replay": rate("replay"),
        "first_try_build": f"{sum(1 for f in fixes if f == 0)}/{len(fixes)}" if fixes else None,
        "avg_fix_attempts": round(sum(fixes) / len(fixes), 2) if fixes else None,
        "latency_p50_s": secs[len(secs) // 2] if secs else None,
        "latency_max_s": secs[-1] if secs else None,
    }
