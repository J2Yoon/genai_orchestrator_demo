"""분석 agent 평가 채점 (A0). 규칙으로만 채점한다 (LLM 없음).

판정 근거는 가능한 한 구조화된 산출물(analysis JSON: verdict, root_cause, onset, thresholds)에서 읽는다.
"""
from datetime import date

from contracts import store
from contracts.analysis_schema import AnalysisRecord
from contracts.schemas import AgentResponse

SECTIONS = ("결론", "핵심 수치", "근거", "가정과 한계")


def _has(text: str, item) -> bool:
    if isinstance(item, (list, tuple)):
        return any(str(x) in text for x in item)
    return str(item) in text


def load_record(resp: AgentResponse) -> AnalysisRecord | None:
    aid = next((a.id for a in resp.artifacts if a.kind == "analysis"), None)
    if not aid:
        return None
    try:
        return store.load_analysis(aid)
    except store.StoreError:
        return None


def grade(item: dict, resp: AgentResponse, record: AnalysisRecord | None, summary: dict | None = None) -> dict:
    """반환: {checks: {이름: bool}, fails: [사유], passed: bool}. summary = 분석 agent의 summary 로그(있으면)."""
    checks: dict[str, bool] = {}
    fails: list[str] = []
    text = resp.result or ""

    def record_check(name: str, ok: bool, why: str) -> None:
        checks[name] = ok
        if not ok:
            fails.append(why)

    # 0) 상태
    want = item.get("status", "ok")
    if want == "missing_info":
        record_check("status", resp.status == "error" and resp.error_kind == "missing_info",
                     f"기대 missing_info, 실제 {resp.status}/{resp.error_kind}")
    else:
        record_check("status", resp.status == "ok", f"기대 ok, 실제 {resp.status}/{resp.error_kind}: {(resp.error or '')[:80]}")

    if "max_db_calls" in item and summary and summary.get("db_calls") is not None:
        record_check("db_calls", summary["db_calls"] <= item["max_db_calls"],
                     f"DB 호출 {summary['db_calls']}회 (상한 {item['max_db_calls']})")

    if want == "missing_info" or resp.status != "ok":
        return {"checks": checks, "fails": fails, "passed": not fails}

    # 1) 결과 구성 4구획
    missing_sec = [s for s in SECTIONS if s not in text]
    record_check("sections", not missing_sec, f"구획 없음: {missing_sec}")

    needs_record = any(k in item for k in ("verdict", "root_cause", "onset", "thresholds"))
    if needs_record and record is None:
        record_check("analysis_record", False, "analysis 산출물(analysis_id)이 없음")
        record_only = False
    else:
        record_only = record is not None

    # 2) 판정
    if "verdict" in item and record_only:
        record_check("verdict", record.verdict in item["verdict"], f"verdict {record.verdict} (기대 {item['verdict']})")

    # 3) 원인 설비·챔버·공정
    if "root_cause" in item and record_only:
        rc = record.root_cause
        for key, expected in item["root_cause"].items():
            actual = getattr(rc, key, None) if rc else None
            record_check(f"root_cause:{key}", str(actual).upper() == str(expected).upper(), f"root_cause.{key} = {actual} (기대 {expected})")

    # 4) 센서
    if "sensor" in item:
        in_rec = bool(record and any(t.sensor == item["sensor"] for t in record.thresholds))
        record_check("sensor", in_rec or item["sensor"] in text, f"센서 {item['sensor']}가 산출물·본문에 없음")

    # 5) 시작 시점
    if "onset" in item and record_only:
        ok = False
        try:
            delta = abs((date.fromisoformat(str(record.onset)[:10]) - date.fromisoformat(item["onset"]["date"])).days)
            ok = delta <= item["onset"]["tolerance_days"]
        except (TypeError, ValueError):
            pass
        record_check("onset", ok, f"onset {record.onset} (기대 {item['onset']['date']} ±{item['onset']['tolerance_days']}일)")

    # 6) 인터록 임계치
    if "thresholds" in item and record_only:
        exp = item["thresholds"]
        th = next((t for t in record.thresholds if t.sensor == exp["sensor"]), None)
        if th is None:
            record_check("threshold", False, f"thresholds에 {exp['sensor']} 없음")
        else:
            ok = (exp["warn"][0] <= th.warn <= exp["warn"][1] and exp["hold"][0] <= th.hold <= exp["hold"][1]
                  and th.warn < th.hold <= exp["max_hold"])
            record_check("threshold", ok, f"WARN {th.warn} / HOLD {th.hold} (기대 WARN {exp['warn']}, HOLD {exp['hold']}, ≤{exp['max_hold']})")

    # 7) 본문
    if item.get("text_contains"):
        miss = [i for i in item["text_contains"] if not _has(text, i)]
        record_check("text", not miss, f"본문에 없음: {miss}")
    if item.get("text_excludes"):
        bad = [i for i in item["text_excludes"] if i in text]
        record_check("text_excludes", not bad, f"본문에 있으면 안 됨: {bad}")

    # 8) 분석 agent가 스스로 잡은 숫자 불일치 (summary 로그)
    if summary and summary.get("number_mismatch") is not None:
        record_check("numbers", summary["number_mismatch"] == 0, f"근거 없는 숫자 {summary['number_mismatch']}개")

    return {"checks": checks, "fails": fails, "passed": not fails}


def summarize(rows: list[dict]) -> dict:
    def rate(prefix: str) -> str | None:
        vals = [v for r in rows for k, v in r["checks"].items() if k.split(":")[0] == prefix]
        return f"{sum(vals)}/{len(vals)}" if vals else None

    by_kind: dict[str, list[bool]] = {}
    for r in rows:
        by_kind.setdefault(r["kind"], []).append(r["passed"])
    secs = sorted(r["seconds"] for r in rows)
    db = [r["db_calls"] for r in rows if r.get("db_calls") is not None]
    return {
        "pass_pct": round(100.0 * sum(r["passed"] for r in rows) / len(rows), 1) if rows else None,
        "by_kind": {k: f"{sum(v)}/{len(v)}" for k, v in by_kind.items()},
        "root_cause_hit": rate("root_cause"),
        "verdict": rate("verdict"),
        "onset": rate("onset"),
        "threshold": rate("threshold"),
        "sections": rate("sections"),
        "missing_info": f"{sum(r['passed'] for r in rows if r['kind'] == 'missing')}/{sum(r['kind'] == 'missing' for r in rows)}",
        "numbers": rate("numbers"),
        "avg_db_calls": round(sum(db) / len(db), 1) if db else None,
        "latency_p50_s": secs[len(secs) // 2] if secs else None,
        "latency_max_s": secs[-1] if secs else None,
    }
