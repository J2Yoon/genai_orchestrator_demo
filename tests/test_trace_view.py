"""추적 보기 (LLM 없음) — docs/trace_view_plan.md. 가짜 로그를 써 넣고 읽는다."""
import json
import time

from fastapi.testclient import TestClient

from contracts import trace_view as tv
from contracts.log_utils import daily_path

T0 = time.time() - 600  # 10분 전에 시작한 요청


def write(agent, event, ts, **fields):
    p = daily_path(agent)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": ts, "agent": agent, "event": event, **fields}, ensure_ascii=False) + "\n")


def seed(trace="tr-00000000tv", fail=False):
    """Main 100초: 분석 5~85초(그 안에서 DB 10~20초, 30~42초), 답 작성."""
    for s, e in ((10, 20), (30, 42)):
        write("db", "summary", T0 + e - 0.1, trace_id=trace, llm_calls=3, input_tokens=30000, cache_read_tokens=27000,
              output_tokens=500, sql_runs=1, attempts=0, final_sql=f"SELECT {s}")
        write("db", "invoke", T0 + e, trace_id=trace, depth=2, elapsed_ms=(e - s) * 1000, status="ok")
    write("analysis", "summary", T0 + 84.9, trace_id=trace, llm_calls=12, input_tokens=150000, cache_read_tokens=135000,
          output_tokens=6000, skill="yield_trend", db_calls=2, python_runs=4, repaired=True, number_mismatch=0)
    if fail:
        write("analysis", "invoke", T0 + 85, trace_id=trace, depth=1, elapsed_ms=80000, status="error", error_kind="system",
              error_code="DB_TIMEOUT", caused_by={"agent": "db", "error_code": "DB_TIMEOUT"}, timed_out=False, error="DB 실패")
    else:
        write("analysis", "invoke", T0 + 85, trace_id=trace, depth=1, elapsed_ms=80000, status="ok")
    write("main", "summary", T0 + 100, trace_id=trace, session_id="s", status="system" if fail else "ok", user="지난주 수율 추이 분석",
          user_id="proc01", dept="공정설계", route=["analysis"], step_status=["system" if fail else "ok"],
          tasks=[{"agent": "analysis", "task": "2026-11-16 ~ 2026-11-22 수율 추이 분석", "refs": []}], answer="결론 …",
          llm_calls=2, input_tokens=16000, cache_read_tokens=8000, output_tokens=900, elapsed_s=100.0)


def test_build_trace_spans_and_totals(tmp_shared):
    seed()
    t = tv.build_trace("tr-00000000tv")
    assert [(s["agent"], s["depth"], s["start_s"], s["dur_s"]) for s in t["spans"]] == [
        ("analysis", 1, 5.0, 80.0), ("db", 2, 10.0, 10.0), ("db", 2, 30.0, 12.0)]
    assert t["elapsed_s"] == 100.0 and t["main_own_s"] == 20.0  # 100 − 분석 80 (DB는 분석 안에 있으니 다시 빼지 않는다)
    assert t["spans"][0]["detail"]["skill"] == "yield_trend" and t["spans"][0]["task"] == "2026-11-16 ~ 2026-11-22 수율 추이 분석"
    assert [s["detail"]["final_sql"] for s in t["spans"][1:]] == ["SELECT 10", "SELECT 30"]  # 요약이 제 구간에 붙는다
    assert t["totals"] == {"llm_calls": 20, "input_tokens": 226000, "output_tokens": 7900, "cache_read_tokens": 197000, "cache_pct": 87}
    assert t["main"]["cache_pct"] == 50


def test_failure_cause_shown_on_span(tmp_shared):
    seed("tr-00000000tf", fail=True)
    t = tv.build_trace("tr-00000000tf")
    a = t["spans"][0]
    assert t["status"] == "system" and a["status"] == "system" and a["error_code"] == "DB_TIMEOUT"
    assert a["caused_by"] == {"agent": "db", "error_code": "DB_TIMEOUT"} and a["error"] == "DB 실패"


def test_list_newest_first_and_missing(tmp_shared):
    seed("tr-00000000t1")
    write("main", "summary", T0 + 300, trace_id="tr-00000000t2", status="ok", user="안녕", route=[], elapsed_s=2.0)
    rows = tv.list_traces()
    assert [r["trace_id"] for r in rows] == ["tr-00000000t2", "tr-00000000t1"] and rows[1]["cache_pct"] == 50
    assert len(tv.list_traces(limit=1)) == 1
    assert tv.build_trace("tr-nope") is None


def test_parallel_spans_main_time_counts_overlap_once(tmp_shared):
    tr = "tr-00000000tp"
    for end, dur in ((18, 14), (21, 17)):  # 동시에 시작한 DB 호출 2개 (4~18초, 4~21초)
        write("db", "invoke", T0 + end, trace_id=tr, depth=1, elapsed_ms=dur * 1000, status="ok")
    write("main", "summary", T0 + 27, trace_id=tr, status="ok", user="각각 보여줘", route=["db", "db"], elapsed_s=27.0)
    t = tv.build_trace(tr)
    assert t["main_own_s"] == 10.0  # 27 − (4~21초 = 17초). 겹친 14초를 두 번 빼지 않는다


def test_web_access(tmp_shared, monkeypatch):
    from web.app import app
    seed("tr-00000000tw")
    c = TestClient(app)
    monkeypatch.delenv("TRACE_VIEW_USERS", raising=False)
    assert c.get("/trace").status_code == 200
    # 관리자(config/users.json의 role=admin)만 본다
    assert c.get("/api/traces", params={"user_id": "admin01"}).json()["traces"][0]["trace_id"] == "tr-00000000tw"
    assert c.get("/api/trace/tr-00000000tw", params={"user_id": "admin01"}).json()["spans"][0]["agent"] == "analysis"
    for uid in ("proc01", "hr01", "nobody"):  # 일반 사용자·없는 사용자
        assert c.get("/api/traces", params={"user_id": uid}).status_code == 403, uid
        assert c.get("/api/trace/tr-00000000tw", params={"user_id": uid}).status_code == 403, uid
    assert c.get("/api/traces").status_code == 403  # 사용자를 안 보내면 기본 사용자로 넘어가지 않는다
    assert c.get("/api/trace/tr-nope", params={"user_id": "admin01"}).status_code == 404
    # 흐름도 이벤트 (agent_flow_plan): 같은 권한, 기록이 없으면 빈 목록
    assert c.get("/api/trace/tr-00000000tw/flow", params={"user_id": "admin01"}).json()["events"] == []
    assert c.get("/api/trace/tr-00000000tw/flow", params={"user_id": "proc01"}).status_code == 403
    assert c.get("/api/trace/bad id/flow", params={"user_id": "admin01"}).status_code == 400
    monkeypatch.setenv("TRACE_VIEW_USERS", "hr01")  # 설정으로 추가 허용
    assert c.get("/api/traces", params={"user_id": "hr01"}).status_code == 200
    assert c.get("/api/traces", params={"user_id": "admin01"}).status_code == 200
    assert c.get("/api/traces", params={"user_id": "proc01"}).status_code == 403


def test_admin_flag_comes_from_server_user_list():
    from contracts.tool_hooks import is_admin, list_users
    flags = {u["user_id"]: u["admin"] for u in list_users()}
    assert flags["admin01"] is True and flags["proc01"] is False and flags["hr01"] is False
    assert is_admin("admin01") and not is_admin("proc01") and not is_admin(None) and not is_admin("nobody")
    html = open("web/index.html", encoding="utf-8").read()
    assert 'id="traceLink"' in html and "hidden" in html.split('id="traceLink"')[1].split(">")[0]  # 기본은 숨김


# ---------------- 흐름도 상세 (docs/flow_detail_plan.md) ----------------
def _audit(agent, tool, ts, ms, decision="allow", **kw):
    from contracts.tool_hooks import audit_target

    p = audit_target()
    p.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts": ts, "agent": agent, "tool": tool, "trace_id": "tr-00000000fd", "args": kw.pop("args", ""), "decision": decision,
           "rule": "r", "elapsed_ms": None if decision == "deny" else ms, **kw}
    if decision == "allow":
        rec.setdefault("outcome", "ok")
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _ev(agent, kind, step, ts, **kw):
    return {"ts": ts, "agent": agent, "depth": 1, "kind": kind, "step": step, "label": step, **kw}


def test_flow_details_pairs_calls(tmp_shared):
    tr = "tr-00000000fd"
    # 계산 3번(순서대로), 동시에 시작한 SQL 2개(짧은 것이 먼저 끝남), 거부 1번
    for n, (s, ms) in enumerate(((10, 500), (12, 700), (14, 300)), start=1):
        _audit("analysis", "run_python", T0 + s + ms / 1000, ms, args="code")
        write("analysis", "python", T0 + s + ms / 1000, trace_id=tr, n=n, ok=n != 2, code=f"print({n})", error="E" if n == 2 else "")
    _audit("db", "run_sql", T0 + 20 + 5.0, 5000, args="q1")  # 20초 시작, 5초
    _audit("db", "run_sql", T0 + 20.1 + 1.0, 1000, args="q2")  # 20.1초 시작, 1초 → 먼저 끝남
    write("db", "tool", T0 + 20, trace_id=tr, tool="run_sql", sql="SELECT 1", params={})
    write("db", "tool", T0 + 20.1, trace_id=tr, tool="run_sql", sql="SELECT 2", params={"a": 1})
    _audit("analysis", "run_python", T0 + 30, 0, decision="deny", reason="상한")
    write("db", "structured", T0 + 19, trace_id=tr, structured={"request_type": "lookup"})
    write("analysis", "plan", T0 + 5, trace_id=tr, plan={"skill": "yield_trend"})
    events = []
    for s, ms in ((10, 500), (12, 700), (14, 300)):
        events += [_ev("analysis", "start", "run_python", T0 + s), _ev("analysis", "end", "run_python", T0 + s + ms / 1000, elapsed_ms=ms, status="ok")]
    events += [_ev("db", "start", "run_sql", T0 + 20), _ev("db", "start", "run_sql", T0 + 20.1),
               _ev("db", "end", "run_sql", T0 + 21.1, elapsed_ms=1000, status="ok"), _ev("db", "end", "run_sql", T0 + 25, elapsed_ms=5000, status="ok"),
               _ev("analysis", "end", "run_python", T0 + 30, status="denied"), _ev("analysis", "info", "think", T0 + 31)]
    d = tv.flow_details(tr, events)
    calls, ev = d["calls"], d["events"]
    code = lambda e: calls[e["call"]].get("code")  # noqa: E731
    assert [code(e) for e in ev[:6]] == ["print(1)"] * 2 + ["print(2)"] * 2 + ["print(3)"] * 2  # 같은 도구 순서대로
    assert calls[ev[2]["call"]]["error"] == "E" and calls[ev[2]["call"]]["ok"] is False
    sql = lambda e: calls[e["call"]]["sql"]  # noqa: E731
    assert [sql(e) for e in ev[6:10]] == ["SELECT 1", "SELECT 2", "SELECT 2", "SELECT 1"]  # 먼저 끝난 짧은 호출에 맞게
    assert calls[ev[10]["call"]]["decision"] == "deny" and calls[ev[10]["call"]]["reason"] == "상한"
    assert "call" not in ev[11]  # 도구가 아닌 줄
    assert d["agents"]["analysis"]["plan"]["skill"] == "yield_trend" and d["agents"]["db"]["structured"][0]["request_type"] == "lookup"


def test_flow_details_without_logs_and_long_code(tmp_shared):
    tr = "tr-00000000fd"
    events = [_ev("db", "start", "run_sql", T0), _ev("db", "end", "run_sql", T0 + 1, elapsed_ms=1000, status="ok")]
    d = tv.flow_details(tr, events)
    assert d["calls"] == [] and all("call" not in e for e in d["events"])  # 짝 없으면 빈칸
    _audit("analysis", "run_python", T0 + 1, 100)
    write("analysis", "python", T0 + 1, trace_id=tr, n=1, ok=True, code="x" * (tv.DETAIL_CHARS + 50), error="")
    c = tv.flow_details(tr, [])["calls"][0]
    assert len(c["code"]) < tv.DETAIL_CHARS + 20 and c["code"].endswith("(+50자)")


# ---------------- 질문 화면 흐름도 (docs/flow_live_plan.md) ----------------
def test_my_flow_owner_and_admin(tmp_shared, monkeypatch):
    from contracts import cancel, progress
    from contracts.context import request_context
    from web.app import app

    c = TestClient(app)
    tr = "tr-00000000fl"
    seed(tr)  # Main 요약의 user_id = proc01
    with request_context(tr, 0, "main"):
        progress.emit("start", "agent", "Main 작업 시작")
        progress.tool_start("main", "read_skill", {"name": "yield_trend"})
    _audit("main", "read_skill", T0, 10, args="yield_trend")
    get = lambda uid: c.get(f"/api/flow/{tr}", params={"user_id": uid})  # noqa: E731
    mine = get("proc01")
    assert mine.status_code == 200 and mine.json()["details"] is True and "calls" in mine.json()  # 본인: 상세까지 (기본)
    assert [e["step"] for e in mine.json()["events"]] == ["agent", "read_skill"]
    monkeypatch.setenv("FLOW_DETAILS_FOR_OWNER", "0")  # 끄면 본인은 이름·상태만
    off = get("proc01").json()
    assert off["details"] is False and "calls" not in off
    assert get("admin01").json()["details"] is True  # 관리자는 그대로
    monkeypatch.delenv("FLOW_DETAILS_FOR_OWNER")
    assert get("hr01").status_code == 403 and get("nobody").status_code == 403  # 남의 질문
    assert c.get(f"/api/flow/{tr}").status_code == 403
    adm = get("admin01").json()
    assert adm["details"] is True and "calls" in adm  # 관리자: 호출 상세까지
    cancel.register_owner(tr, "hr01")  # 진행 소유 표시가 있으면 그것이 먼저
    assert get("hr01").status_code == 200
    assert c.get("/api/flow/bad id", params={"user_id": "proc01"}).status_code == 400
    assert c.get("/flow.js").status_code == 200 and c.get("/flow.css").status_code == 200
