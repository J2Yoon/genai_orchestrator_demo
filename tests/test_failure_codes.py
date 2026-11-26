"""T4 실패 원인 코드 (LLM 없음) — docs/failure_handling_plan.md."""
import httpx
import pytest
from fastapi.testclient import TestClient

from contracts.client import call_agent
from contracts.context import request_context
from contracts.errors import classify_exception, describe
from contracts.schemas import AgentResponse, UserInfo
from contracts.server import make_app

PROC = UserInfo(user_id="proc01", dept="공정설계")
T = "tr-00000000a9"


def _call(handler):
    with request_context(T, 0, "main", PROC):
        return call_agent("db", "조회", transport=httpx.MockTransport(handler))


# ---------------- client: 하위 agent 호출 실패 ----------------
@pytest.mark.parametrize("status", [500, 501, 502, 503, 504])
def test_http_status_becomes_code(status):
    r = _call(lambda req: httpx.Response(status, text="err"))
    assert (r.error_code, r.error_http) == ("AGENT_HTTP", status)
    cause, _, retry = describe(r.error_code, "db", r.error_http)
    assert f"HTTP {status}" in cause and "DB agent" in cause
    assert retry is (status != 501)  # 지원하지 않는 기능은 다시 해도 같다


def test_connect_timeout_contract():
    def down(req):
        raise httpx.ConnectError("refused")

    def slow(req):
        raise httpx.ReadTimeout("slow")

    assert _call(down).error_code == "AGENT_DOWN"
    assert _call(slow).error_code == "AGENT_TIMEOUT"
    assert _call(lambda req: httpx.Response(200, json={"oops": 1})).error_code == "BAD_CONTRACT"


# ---------------- server: 예외 분류 ----------------
class FakeAnthropicError(Exception):
    __module__ = "anthropic._exceptions"

    def __init__(self, status):
        super().__init__(f"status {status}")
        self.status_code = status


@pytest.mark.parametrize("status,code", [(429, "LLM_RATE_LIMIT"), (529, "LLM_OVERLOADED"), (503, "LLM_OVERLOADED"),
                                         (500, "LLM_SERVER"), (401, "LLM_AUTH"), (400, "LLM_BAD_REQUEST")])
def test_llm_api_errors(status, code):
    def boom(req):
        raise RuntimeError("wrapped") from FakeAnthropicError(status)  # LangChain이 감싸도 원인을 찾는다

    r = TestClient(make_app("analysis", boom)).post("/v1/invoke", json={"task": "t", "trace_id": T, "depth": 1}).json()
    assert (r["error_code"], r["error_http"]) == (code, status)


def test_other_exceptions():
    from langgraph.errors import GraphRecursionError
    assert classify_exception(GraphRecursionError("x"))[0] == "RECURSION_LIMIT"
    assert classify_exception(ValueError("x")) == ("INTERNAL", None)
    cause, _, _ = describe("INTERNAL", "analysis")
    assert cause == "분석 agent 내부 오류입니다"  # 스택·메시지 원문은 화면에 없음


def test_cause_propagates_from_sub_agent():
    """분석 handler 안에서 DB 호출이 DB_TIMEOUT으로 실패 → 분석 응답의 caused_by에 DB 원인."""
    def db_fail(req):
        return httpx.Response(200, json=AgentResponse.fail("쿼리 시간 초과", code="DB_TIMEOUT").model_dump())

    def analysis(req):
        call_agent("db", "웨이퍼 조회", transport=httpx.MockTransport(db_fail))
        return AgentResponse.fail("데이터를 받지 못해 분석하지 못했다")  # 코드 없이 실패

    r = TestClient(make_app("analysis", analysis)).post("/v1/invoke", json={"task": "t", "trace_id": T, "depth": 1}).json()
    assert r["caused_by"]["agent"] == "db" and r["caused_by"]["error_code"] == "DB_TIMEOUT"
    assert r["error_code"] == "DB_TIMEOUT"


def test_db_final_failure_codes():
    from agents.db_agent import state as st
    from agents.db_agent.responder import build_response
    s = st.RequestState()
    s.attempts.append(st.Attempt("run_sql", "SELECT 1", "timeout", "쿼리가 30초 안에 끝나지 않았습니다.", 0))
    assert build_response(s, "").error_code == "DB_TIMEOUT"
    s.attempts.append(st.Attempt("run_sql", "SELECT 1", "needs_scope", "범위", 0))
    assert build_response(s, "").error_code == "DB_SCOPE"


# ---------------- Main: 화면 문구 · 뒤 단계 막기 · 다시 시도 ----------------
def _step(agent, status="ok", error=None):
    return {"agent": agent, "task": "t", "refs": [], "status": status, "output": "", "artifacts": [], "elapsed_ms": 1,
            "notes": [], "error": error}


def test_limit_shows_path_code_and_action():
    from agents.main_agent.notes import limits
    out = limits([_step("analysis"), _step("analysis", "system", {"code": "DB_TIMEOUT", "http": None,
                                                                  "caused_by": {"agent": "db", "error_code": "DB_TIMEOUT"}})])
    assert len(out) == 1  # 앞에서 성공했어도 마지막이 실패면 남는다 (뒤에 성공이 있어야 빠진다)
    assert limits([_step("analysis", "system", {"code": "LLM_SERVER", "http": 500}), _step("analysis")]) == []  # 재시도 성공
    out = limits([_step("analysis", "system", {"code": "DB_TIMEOUT", "caused_by": {"agent": "db", "error_code": "DB_TIMEOUT"}})])
    assert out[0]["text"] == "분석 → 데이터 조회: DB 쿼리가 제한 시간 안에 끝나지 않았습니다 (DB_TIMEOUT) — 기간·대상을 좁혀 다시 요청하세요"
    out = limits([_step("db", "system", {"code": "AGENT_HTTP", "http": 503})])
    assert "HTTP 503 일시 중단" in out[0]["text"] and "(AGENT_HTTP)" in out[0]["text"]


def test_codegen_blocked_after_failed_analysis(monkeypatch):
    from agents.main_agent import state as st
    from agents.main_agent import tools as mt
    calls = []
    monkeypatch.setattr(mt, "call_agent", lambda *a, **k: calls.append(a[0]) or AgentResponse.fail("x", code="LLM_OVERLOADED", http=529))
    with st.turn_state("tr-00000000a8", ""):
        mt._call("analysis", "기준값 분석")
        out = mt._call("codegen", "코드 만들어")
        assert out.startswith("[차단]") and st.current().steps[-1].error == {"code": "BLOCKED"}
    assert calls == ["analysis"]  # 코드 생성은 부르지 않음

    calls.clear()
    monkeypatch.setattr(mt, "call_agent", lambda *a, **k: calls.append(a[0]) or AgentResponse.ok("ok"))
    with st.turn_state("tr-00000000a7", ""):
        mt._call("codegen", "앞 턴 분석 ID로 코드")  # 이번 요청에 실패한 분석이 없으면 막지 않음
    assert calls == ["codegen"]


def test_retry_suggestion_only_for_retryable():
    from agents.main_agent.suggest import build
    lims = [{"kind": "못 함", "text": "x", "code": "LLM_OVERLOADED", "retry": True, "agent": "analysis"},
            {"kind": "못 함", "text": "y", "code": "BLOCKED", "retry": False, "agent": "codegen"}]
    labels = [s["label"] for s in build("지난주 원인 분석해서 코드", [], [], PROC, lims)]
    assert "분석 다시 시도" in labels and "코드 생성 다시 시도" not in labels
    scope = [{"kind": "못 함", "text": "z", "code": "DB_SCOPE", "retry": False, "agent": "db"}]
    s = build("원시 센서 보여줘", [], [], PROC, scope)
    assert s[0]["kind"] == "fill" and s[0]["label"] == "대상·기간 지정해서 다시"
