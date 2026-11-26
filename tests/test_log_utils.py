"""R0: 로그 날짜별 분리 · 읽기 · 보관 기간 정리 (LLM 없음)."""
import json
from datetime import date, datetime, timedelta

from contracts import log_utils as lu
from contracts import tool_hooks as th


def test_log_event_goes_to_daily_file():
    lu.log_event("db", "summary", trace_id="tr-a", attempts=1)
    p = lu.daily_path("db")
    assert p.parent.name == "db" and p.name == f"{datetime.now().date().isoformat()}.jsonl"
    rec = json.loads(p.read_text(encoding="utf-8").splitlines()[-1])
    assert (rec["agent"], rec["event"], rec["trace_id"]) == ("db", "summary", "tr-a")


def test_read_events_spans_days_and_legacy_file():
    base = lu.logs_dir()
    (base).mkdir(parents=True, exist_ok=True)
    (base / "analysis.jsonl").write_text(json.dumps({"event": "summary", "trace_id": "tr-old"}) + "\nnot json\n",
                                         encoding="utf-8")  # R0 이전 위치
    d1, d2 = date(2026, 11, 20), date(2026, 11, 21)
    for d, t in ((d2, "tr-2"), (d1, "tr-1")):
        p = lu.daily_path("analysis", d)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"event": "summary", "trace_id": t}) + "\n" + json.dumps({"event": "call", "trace_id": t}) + "\n",
                     encoding="utf-8")
    ids = [r["trace_id"] for r in lu.read_events("analysis", event="summary")]
    assert ids == ["tr-old", "tr-1", "tr-2"]  # 옛 파일 → 날짜 순, 깨진 줄은 건너뜀
    assert [r["trace_id"] for r in lu.read_events("analysis", event="summary", since=d2)] == ["tr-old", "tr-2"]
    assert [r["event"] for r in lu.read_events("analysis", trace_id="tr-1")] == ["summary", "call"]


def test_read_summaries_keeps_last_per_trace():
    lu.log_event("codegen", "summary", trace_id="tr-x", status="error")
    lu.log_event("codegen", "summary", trace_id="tr-x", status="ok")
    lu.log_event("codegen", "call", trace_id="tr-y")
    s = lu.read_summaries("codegen")
    assert set(s) == {"tr-x"} and s["tr-x"]["status"] == "ok"


def test_cleanup_removes_only_expired_dated_files():
    today = date(2026, 11, 26)
    keep, old = lu.daily_path("main", today - timedelta(days=13)), lu.daily_path("main", today - timedelta(days=15))
    for p in (keep, old):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{}\n", encoding="utf-8")
    (keep.parent / "notes.jsonl").write_text("{}\n", encoding="utf-8")  # 날짜 이름이 아닌 파일은 건드리지 않음
    assert lu.cleanup("main", today=today) == 1
    assert keep.exists() and not old.exists() and (keep.parent / "notes.jsonl").exists()


def test_retention_defaults_and_env(monkeypatch):
    assert lu.retention_days("db") == 14 and lu.retention_days(lu.AUDIT_NAME) == 90
    monkeypatch.setenv("LOG_RETENTION_DAYS", "3")
    monkeypatch.setenv("AUDIT_RETENTION_DAYS", "bad")
    assert lu.retention_days("db") == 3 and lu.retention_days(lu.AUDIT_NAME) == 90


def test_new_day_file_triggers_cleanup():
    old = lu.daily_path("db", datetime.now().date() - timedelta(days=30))
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text("{}\n", encoding="utf-8")
    lu.log_event("db", "x")  # 오늘 파일이 처음 생기면서 정리
    assert not old.exists()


def test_audit_folder_mode_daily_and_read(tmp_path, monkeypatch):
    folder = tmp_path / "audit_dir"
    monkeypatch.setenv("TOOL_AUDIT_PATH", str(folder))
    th.audit({"agent": "db", "tool": "run_sql", "trace_id": "tr-au", "decision": "allow", "args": {"sql": "x"}})
    day_file = folder / f"{datetime.now().date().isoformat()}.jsonl"
    assert day_file.exists()
    (tmp_path / "audit_dir.jsonl").write_text(json.dumps({"trace_id": "tr-legacy", "decision": "deny"}) + "\n",
                                              encoding="utf-8")  # 옛 단일 파일도 같이 읽힘
    rows = th.read_audit()
    assert [r["trace_id"] for r in rows] == ["tr-legacy", "tr-au"]
    assert th.read_audit(trace_id="tr-au")[0]["decision"] == "allow"


def test_audit_file_mode_still_works(tmp_path, monkeypatch):
    f = tmp_path / "one.jsonl"
    monkeypatch.setenv("TOOL_AUDIT_PATH", str(f))
    th.audit({"agent": "main", "tool": "call_db_agent", "decision": "deny"})
    assert f.exists() and th.read_audit()[0]["tool"] == "call_db_agent"


def test_default_audit_target_is_folder(monkeypatch):
    monkeypatch.delenv("TOOL_AUDIT_PATH", raising=False)
    t = th.audit_target()
    assert t.suffix == "" and t.name == "tool_audit"
