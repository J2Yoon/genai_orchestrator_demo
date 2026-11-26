"""M-7: 하위 agent에 마감 시각 전달 (LLM 없음) — docs/deadline_plan.md."""
import json
import sqlite3
import sys
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from contracts import cancel
from contracts import tool_hooks as th
from contracts.client import DEADLINE_MARGIN_S, call_agent
from contracts.config import TIMEOUTS
from contracts.context import remaining_time, request_context
from contracts.schemas import AgentRequest, AgentResponse, UserInfo
from contracts.server import make_app

PROC = UserInfo(user_id="proc01", dept="공정설계")
T = "tr-00000000d1"


def _capture():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=AgentResponse.ok("ok").model_dump())

    return seen, httpx.MockTransport(handler)


# ---------------- 보내는 쪽 ----------------
def test_budget_is_timeout_minus_margin():
    seen, tr = _capture()
    with request_context(T, 0, "main", PROC):  # Main: 자기 마감 없음 → 지정 타임아웃 기준
        call_agent("analysis", "원인", timeout=195, transport=tr)
    assert seen[0]["time_budget_s"] == pytest.approx(195 - DEADLINE_MARGIN_S)


def test_nested_call_limited_by_own_deadline():
    seen, tr = _capture()
    with request_context(T, 1, "analysis", PROC, time_budget_s=10):  # 분석 agent가 10초 남음
        call_agent("db", "웨이퍼 조회", transport=tr)  # DB 기본 타임아웃 60초
    assert 6 < seen[0]["time_budget_s"] <= 10 - DEADLINE_MARGIN_S + 0.01


def test_no_call_after_deadline():
    seen, tr = _capture()
    with request_context(T, 1, "analysis", PROC, time_budget_s=0.01):
        time.sleep(0.05)
        with pytest.raises(cancel.DeadlineExceeded):
            call_agent("db", "조회", transport=tr)
    assert seen == []


def test_old_caller_without_budget_unchanged():
    assert AgentRequest(task="t", trace_id=T).time_budget_s is None
    with request_context(T, 1, "db", PROC):
        assert remaining_time() is None
        cancel.raise_if_cancelled()  # 마감 없음 → 아무 일 없음
    seen, tr = _capture()
    with request_context(T, 0, "main", PROC):
        call_agent("db", "조회", transport=tr)
    assert seen[0]["time_budget_s"] == pytest.approx(TIMEOUTS["db"] - DEADLINE_MARGIN_S)


# ---------------- 받는 쪽 ----------------
def _slow_handler(req):
    """도구 사이마다 확인하는 agent 흉내: 0.1초씩 일하며 hook을 지난다."""
    mw = th.tool_hook_middleware("db")
    call = SimpleNamespace(tool_call={"name": "list_tables", "args": {}, "id": "c"})
    for _ in range(100):
        time.sleep(0.1)
        mw.wrap_tool_call(call, lambda r: "ok")
    return AgentResponse.ok("다 했다")


def test_server_stops_at_deadline_and_says_timeout():
    c = TestClient(make_app("db", _slow_handler))
    t0 = time.perf_counter()
    r = c.post("/v1/invoke", json={"task": "t", "trace_id": T, "depth": 1, "user": PROC.model_dump(),
                                   "time_budget_s": 0.5}).json()
    assert time.perf_counter() - t0 < 3  # 10초 걸릴 일을 0.5초 근처에서 멈춤
    assert r["status"] == "error" and r["error_kind"] == "system" and r["error"].startswith("[시간 초과]")
    from contracts import progress as pg
    end = [e for e in pg.read(T) if e["kind"] == "end" and e["step"] == "agent"][-1]
    assert "시간 초과" in end["label"]


def test_swallowed_deadline_still_reported_as_timeout():
    def swallowing(req):
        time.sleep(0.3)
        try:
            cancel.raise_if_cancelled()
        except Exception:  # noqa: BLE001 - 일부 handler처럼 삼킨다
            return AgentResponse.fail("뭔가 실패")
        return AgentResponse.ok("x")

    c = TestClient(make_app("db", swallowing))
    r = c.post("/v1/invoke", json={"task": "t", "trace_id": T, "depth": 1, "time_budget_s": 0.1}).json()
    assert r["error"].startswith("[시간 초과]")


def test_success_just_after_deadline_is_kept():
    c = TestClient(make_app("db", lambda req: time.sleep(0.2) or AgentResponse.ok("늦었지만 완료")))
    r = c.post("/v1/invoke", json={"task": "t", "trace_id": T, "depth": 1, "time_budget_s": 0.1}).json()
    assert r["status"] == "ok"  # 호출자는 여유 시간 동안 아직 기다린다


def test_cancel_wins_over_deadline():
    cancel.register_owner(T, "proc01")
    cancel.request(T, "proc01")
    with request_context(T, 1, "db", PROC, time_budget_s=0.0):
        with pytest.raises(cancel.RequestCancelled) as e:
            cancel.raise_if_cancelled()
    assert type(e.value) is cancel.RequestCancelled


# ---------------- 확인 지점 ----------------
def test_long_sql_stops_at_deadline(tmp_path):
    from agents.db_agent.executor import run_query

    db = tmp_path / "x.db"
    sqlite3.connect(db).close()
    heavy = "WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM c WHERE n < 100000000) SELECT count(*) FROM c"
    with request_context(T, 1, "db", PROC, time_budget_s=0.5):
        t0 = time.perf_counter()
        with pytest.raises(cancel.DeadlineExceeded):
            run_query(db, heavy, None, timeout_s=60, max_rows=10)
        assert time.perf_counter() - t0 < 5


def test_process_stops_at_deadline():
    with request_context(T, 1, "codegen", PROC, time_budget_s=1.0):
        t0 = time.perf_counter()
        with pytest.raises(cancel.DeadlineExceeded):
            cancel.run_process([sys.executable, "-c", "import time; time.sleep(30)"], text=True, timeout=60)
        assert time.perf_counter() - t0 < 10
