"""P0: 진행 상태 이벤트 (LLM 없음)."""
import json
import os
import time
from types import SimpleNamespace

import pytest

from contracts import progress as pg
from contracts import tool_hooks as th
from contracts.context import request_context
from contracts.schemas import AgentResponse, UserInfo

PROC = UserInfo(user_id="proc01", dept="공정설계")
HR = UserInfo(user_id="hr01", dept="인사")


def test_emit_and_read_with_after():
    with request_context("tr-pg1", 1, "db"):
        pg.emit("start", "run_sql", "쿼리 실행 중")
        pg.emit("end", "run_sql", "쿼리 실행 중", status="ok", elapsed_ms=12)
    evs = pg.read("tr-pg1")
    assert [e["seq"] for e in evs] == [1, 2] and evs[0]["agent"] == "db" and evs[0]["depth"] == 1
    assert evs[1]["status"] == "ok" and evs[1]["elapsed_ms"] == 12
    assert pg.read("tr-pg1", after=1) == evs[1:]


def test_outside_request_or_bad_trace_is_noop():
    pg.emit("info", "x", "y")  # 요청 밖: 아무것도 안 함
    assert pg.read("../../etc/passwd") == [] and pg.path_for("a/b") is None
    assert pg.read("tr-none") == []


def test_middleware_emits_start_end_with_readable_label_and_detail():
    mw = th.tool_hook_middleware("analysis")
    req = SimpleNamespace(tool_call={"name": "read_skill", "args": {"name": "sensor_correlation"}, "id": "c1"})
    with request_context("tr-pg2", 1, "analysis", PROC):
        mw.wrap_tool_call(req, lambda r: "ok")
    start, end = pg.read("tr-pg2")
    assert (start["kind"], start["label"], start["detail"]) == ("start", "분석 방법(skill) 확인 중", "상관성 분석")
    assert end["kind"] == "end" and end["status"] == "ok" and "elapsed_ms" in end


def test_sql_text_not_exposed():
    with request_context("tr-pg3", 2, "db", PROC):
        th.guarded_run("db", "run_sql", {"sql": "SELECT secret_col FROM wafer_yield"}, lambda: "ok")
        th.guarded_run("db", "describe_table", {"table": "wafer_history"}, lambda: "ok")
    evs = pg.read("tr-pg3")
    assert "secret_col" not in json.dumps(evs, ensure_ascii=False)
    assert evs[0]["label"] == "쿼리 실행 중" and evs[2]["detail"] == "wafer_history"


def test_denied_shows_as_end_denied():
    with request_context("tr-pg4", 1, "db", HR):
        th.guarded_run("db", "run_sql", {"sql": "x"}, lambda: "ok")
    (e,) = pg.read("tr-pg4")
    assert e["status"] == "denied" and e["detail"] == "권한 없음"


def test_server_emits_agent_start_end():
    from fastapi.testclient import TestClient

    from contracts.server import make_app
    c = TestClient(make_app("analysis", lambda req: AgentResponse.ok("x")))
    c.post("/v1/invoke", json={"task": "수율 하락 원인 분석", "trace_id": "tr-pg5", "depth": 1})
    start, end = pg.read("tr-pg5")
    assert start["label"] == "분석 agent 작업 시작" and start["detail"].startswith("수율")
    assert end["label"] == "분석 agent 완료" and end["status"] == "ok"
    c.post("/v1/invoke", json={"task": "t", "trace_id": "tr-pg6", "depth": 1, "user": {"user_id": "hr01", "dept": "인사"}})
    assert pg.read("tr-pg6")[-1]["label"] == "분석 agent 권한 없음"


def test_thinking_label_wraps_model_call():
    mw = th.tool_hook_middleware("db")
    with request_context("tr-pg8", 2, "db"):
        r1 = mw.wrap_model_call(SimpleNamespace(messages=[SimpleNamespace(type="human")]), lambda req: "m1")
        mw.wrap_model_call(SimpleNamespace(messages=[SimpleNamespace(type="ai"), SimpleNamespace(type="tool")]), lambda req: "m2")
    a, b = pg.read("tr-pg8")
    assert r1 == "m1" and (a["kind"], a["label"], b["label"]) == ("info", "쿼리 작성 중", "결과 확인 중")


def test_middleware_adds_no_graph_node():  # B34: before_model 같은 노드 훅은 recursion_limit 단계를 더 쓴다
    from langchain.agents.middleware import AgentMiddleware
    mw = type(th.tool_hook_middleware("db"))
    for hook in ("before_model", "after_model", "before_agent", "after_agent"):
        assert getattr(mw, hook) is getattr(AgentMiddleware, hook), hook


def test_client_trace_validation():
    assert pg.valid_client_trace("tr-0123456789") and pg.valid_client_trace("tr-abcdef0123")
    for bad in (None, "", "tr-XYZ", "tr-0123", "../tr-0123456789", "tr-0123456789/x", "x" * 20):
        assert not pg.valid_client_trace(bad), bad
    with request_context("tr-aaaaaaaaaa", 0, "main"):
        pg.emit("info", "x", "y")
    assert not pg.valid_client_trace("tr-aaaaaaaaaa")  # 이미 쓰인 번호는 거절 (남의 기록에 섞이지 않게)


def test_web_progress_endpoint():
    from fastapi.testclient import TestClient

    from web.app import app
    with request_context("tr-bbbbbbbbbb", 1, "db"):
        pg.emit("start", "run_sql", "쿼리 실행 중")
        pg.emit("end", "run_sql", "쿼리 실행 중", status="ok", elapsed_ms=5)
    c = TestClient(app)
    d = c.get("/api/progress/tr-bbbbbbbbbb?after=1").json()
    assert [e["seq"] for e in d["events"]] == [2]
    assert c.get("/api/progress/tr-none00000").json()["events"] == []
    assert c.get("/api/progress/..%2F..%2Fx").status_code in (400, 404)


def test_long_poll_returns_as_soon_as_event_arrives():
    import threading

    from fastapi.testclient import TestClient

    from web.app import app
    c = TestClient(app)

    def later():
        time.sleep(0.6)
        with request_context("tr-dddddddddd", 1, "db"):
            pg.emit("start", "run_sql", "쿼리 실행 중")

    threading.Thread(target=later).start()
    t0 = time.monotonic()
    d = c.get("/api/progress/tr-dddddddddd?after=0&wait=10").json()
    took = time.monotonic() - t0
    assert [e["label"] for e in d["events"]] == ["쿼리 실행 중"] and 0.5 < took < 3  # 10초를 다 기다리지 않는다


def test_long_poll_times_out_empty_and_caps_wait():
    from fastapi.testclient import TestClient

    import web.app as wa
    c = TestClient(wa.app)
    t0 = time.monotonic()
    assert c.get("/api/progress/tr-eeeeeeeeee?after=0&wait=0.7").json()["events"] == []
    assert 0.6 < time.monotonic() - t0 < 2.5
    assert wa.LONG_POLL_MAX <= 25  # 프록시 유휴 제한보다 짧게


def test_main_uses_client_trace_id():
    from agents.main_agent import server as ms

    class FakeAgent:
        def get_state(self, config):
            raise RuntimeError

        def invoke(self, inp, config=None):
            from langchain_core.messages import AIMessage
            return {"messages": [AIMessage("안녕하세요")]}

    out = ms.handle_chat("안녕", agent=FakeAgent(), trace_id="tr-cccccccccc")
    assert out["trace_id"] == "tr-cccccccccc"
    labels = [e["label"] for e in pg.read("tr-cccccccccc")]
    assert labels[0] == "Main 작업 시작" and labels[-1] == "Main 완료"
    assert ms.handle_chat("안녕", agent=FakeAgent(), trace_id="tr-cccccccccc")["trace_id"] != "tr-cccccccccc"  # 재사용 거절


@pytest.mark.parametrize("task,expected", [
    ("2026-11-09 ~ 2026-11-22 기간에 투입된 웨이퍼별로 다음 컬럼을 조회: wafer_id, lot_id, product_id, yield_pct",
     "2026-11-09 ~ 2026-11-22 기간에 투입된 웨이퍼별로"),
    ("equipment 테이블에서 모든 설비의 eqp_id, chamber, eqp_type, step_id 목록 조회 (전체 기간 무관, 마스터 데이터)",
     "모든 설비의 목록 조회 (전체 기간 무관, 마스터 데이터)"),
    ("LT1120-02 Lot의 수율 조회", "LT1120-02 Lot의 수율"),
    ("2026-11-16 ~ 2026-11-22 기간 수율이 하락한 원인 분석", "2026-11-16 ~ 2026-11-22 기간 수율이 하락한 원인 분석"),
])
def test_plain_task_hides_internal_names(task, expected):  # U2
    assert pg.plain_task(task) == expected


def test_plain_task_keeps_ids_and_truncates():
    t = pg.plain_task("설비 ETCH-02 챔버 CH-B 공정 ETCH_GATE 웨이퍼별 FDC 센서 RF_REFL_PWR의 mean_val, max_val와 track_in 조회")
    assert "ETCH-02" in t and "CH-B" in t and "ETCH_GATE" in t and "mean_val" not in t and len(t) <= 49


def test_codegen_db_call_uses_fixed_purpose():
    with request_context("tr-pg9", 1, "codegen"):
        th.guarded_run("codegen", "db_call", {"task": "equipment 테이블에서 eqp_id, chamber 목록", "purpose": "설비 목록 확인"},
                       lambda: AgentResponse.ok("x"))
    start = pg.read("tr-pg9")[0]
    assert (start["label"], start["detail"]) == ("설비·센서 정보 조회 중", "설비 목록 확인")


def test_eta_from_invoke_logs_and_default(monkeypatch):  # U1
    from contracts.log_utils import log_event
    pg._eta_cache.clear()
    assert pg.expected_seconds("codegen") == {"p50": 70, "p90": 120, "n": 0, "source": "default"}  # 기록 없음
    for ms in (10_000, 20_000, 30_000, 40_000, 50_000, 60_000, 200_000):
        log_event("analysis", "invoke", trace_id="t", status="ok", elapsed_ms=ms)
    log_event("analysis", "invoke", trace_id="t", status="error", elapsed_ms=999_000)  # 실패는 빼고
    e = pg.expected_seconds("analysis")
    assert e["source"] == "log" and e["n"] == 7 and e["p50"] == 40 and e["p90"] == 200
    assert pg.expected_seconds("unknown") is None


def test_main_subcall_start_carries_eta():
    pg._eta_cache.clear()
    with request_context("tr-pg10", 0, "main"):
        th.guarded_run("main", "call_analysis_agent", {"task": "원인 분석"}, lambda: AgentResponse.ok("x"))
        th.guarded_run("db", "run_sql", {"sql": "x"}, lambda: "ok")
    starts = [e for e in pg.read("tr-pg10") if e["kind"] == "start"]
    assert starts[0]["eta"]["p50"] == 180 and "eta" not in starts[1]  # 하위 agent 호출에만


def test_old_files_pruned():
    old = pg.progress_dir() / "tr-old0.jsonl"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text("{}\n", encoding="utf-8")
    t = time.time() - pg.KEEP_SECONDS - 60
    os.utime(old, (t, t))
    with request_context("tr-pg7", 0, "main"):
        pg.emit("info", "x", "y")
    assert not old.exists()
    assert (pg.flow_dir() / "tr-old0.jsonl").exists()  # 흐름도 재생용으로 옮겨 둔다 (agent_flow_plan)


def test_flow_archive_read_and_expiry(monkeypatch):
    old = pg.progress_dir() / "tr-flow1.jsonl"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text(json.dumps({"agent": "main", "kind": "start", "step": "agent"}) + "\n", encoding="utf-8")
    t = time.time() - pg.KEEP_SECONDS - 60
    os.utime(old, (t, t))
    with request_context("tr-pg11", 0, "main"):
        pg.emit("info", "x", "y")
    assert pg.read("tr-flow1") == []  # 진행 조회에서는 사라지고
    assert pg.read_flow("tr-flow1")[0]["step"] == "agent"  # 흐름도에서는 읽힌다
    assert pg.read_flow("tr-pg11")[0]["label"] == "y"  # 진행 중인 것도 읽힌다
    arch = pg.flow_dir() / "tr-flow1.jsonl"
    t = time.time() - 15 * 86400
    os.utime(arch, (t, t))
    with request_context("tr-pg12", 0, "main"):
        pg.emit("info", "x", "y")
    assert not arch.exists()  # 기본 14일 지나면 지운다


def test_flow_keep_zero_deletes(monkeypatch):
    monkeypatch.setenv("FLOW_KEEP_DAYS", "0")
    old = pg.progress_dir() / "tr-flow2.jsonl"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text("{}\n", encoding="utf-8")
    t = time.time() - pg.KEEP_SECONDS - 60
    os.utime(old, (t, t))
    with request_context("tr-pg13", 0, "main"):
        pg.emit("info", "x", "y")
    assert not old.exists() and not (pg.flow_dir() / "tr-flow2.jsonl").exists()
