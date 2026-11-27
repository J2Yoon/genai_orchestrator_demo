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
