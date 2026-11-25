"""H0·H1: 도구 실행 권한 판정, 부서별 권한, 감사 로그, 미들웨어 (LLM 없음)."""
import json
import os
from types import SimpleNamespace

import httpx
import pytest

from contracts import tool_hooks as th
from contracts.client import call_agent
from contracts.context import request_context
from contracts.schemas import UserInfo

S = {"permissions": {
    "default": "deny",
    "db": {"allow": ["run_sql", "list_*"]},
    "analysis": {"allow": ["*"], "deny": ["run_python:*subprocess*"]},
    "open": {"allow": []},
}}


# ---------------- H0: agent별 도구 권한 ----------------
def test_allow_and_glob():
    assert th.check_permission("db", "run_sql", {"sql": "SELECT 1"}, S).allowed
    assert th.check_permission("db", "list_tables", None, S).rule == "allow:list_*"


def test_default_deny_and_unknown_agent():
    d = th.check_permission("db", "drop_table", {}, S)
    assert not d.allowed and d.rule == "default:deny" and "drop_table" in d.reason
    assert not th.check_permission("nobody", "run_sql", {}, S).allowed
    assert th.check_permission("open", "x", {}, {"permissions": {"default": "allow"}}).allowed


def test_deny_beats_allow_and_arg_pattern_case_insensitive():
    bad = th.check_permission("analysis", "run_python", {"code": "import SubProcess"}, S)
    assert not bad.allowed and bad.rule == "deny:run_python:*subprocess*"
    assert th.check_permission("analysis", "run_python", {"code": "df.mean()"}, S).allowed


def test_tool_name_case_sensitive():
    assert not th.check_permission("db", "RUN_SQL", {}, S).allowed


def test_real_settings_cover_current_tools():
    s = th.load_settings()
    assert "_error" not in s
    for agent, tools in {
        "db": ["list_tables", "describe_table", "probe_values", "run_template", "run_sql"],
        "analysis": ["read_skill", "call_db_agent", "describe_data", "run_python", "search_docs", "make_chart", "save_analysis"],
        "main": ["call_db_agent", "call_analysis_agent", "call_codegen_agent"],
        "codegen": ["db_call", "build", "test", "replay"],
    }.items():
        for t in tools:
            assert th.check_permission(agent, t, {"x": 1}, s).allowed, (agent, t)
    assert not th.check_permission("analysis", "run_python", {"code": "os.system('dir')"}, s).allowed


def test_missing_or_broken_file_denies_all(tmp_path, monkeypatch):
    monkeypatch.setenv("TOOL_SETTINGS_PATH", str(tmp_path / "none.json"))
    s = th.load_settings()
    assert "_error" in s and not th.check_permission("db", "run_sql", {}, s).allowed
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("TOOL_SETTINGS_PATH", str(bad))
    assert not th.check_permission("db", "run_sql", {}).allowed


def test_reload_on_change(tmp_path, monkeypatch):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"permissions": {"default": "deny"}}), encoding="utf-8")
    monkeypatch.setenv("TOOL_SETTINGS_PATH", str(p))
    assert not th.check_permission("db", "run_sql", {}).allowed
    p.write_text(json.dumps({"permissions": {"db": {"allow": ["run_sql"]}}}), encoding="utf-8")
    st = p.stat()
    os.utime(p, (st.st_atime, st.st_mtime + 5))
    assert th.check_permission("db", "run_sql", {}).allowed


# ---------------- H1: 부서별 권한 ----------------
PROC = UserInfo(user_id="proc01", dept="공정설계")
CIRCUIT = UserInfo(user_id="circuit01", dept="회로설계")
HR = UserInfo(user_id="hr01", dept="인사")


def test_department_rules_on_real_settings():
    s = th.load_settings()
    assert th.authorize("main", "call_codegen_agent", {}, PROC, s).allowed
    d = th.authorize("main", "call_codegen_agent", {}, CIRCUIT, s)
    assert not d.allowed and d.rule == "dept-deny:main:call_codegen_agent"
    assert th.authorize("main", "call_analysis_agent", {}, CIRCUIT, s).allowed
    assert not th.authorize("db", "run_sql", {}, HR, s).allowed
    assert not th.authorize("db", "run_sql", {}, UserInfo(user_id="x", dept="영업"), s).allowed  # 목록에 없는 부서
    assert th.authorize("db", "run_sql", {}, None, s).allowed  # 사용자 없는 요청(평가 스크립트)
    # 부서가 허용해도 agent 규칙이 막으면 거부
    assert not th.authorize("analysis", "run_python", {"code": "import subprocess"}, PROC, s).allowed


def test_resolve_user_ignores_client_dept():
    assert th.resolve_user("circuit01").dept == "회로설계"
    assert th.resolve_user(None).user_id == "proc01"  # 기본 사용자
    assert th.resolve_user("nobody") is None


# ---------------- H1: 감사 로그 · 미들웨어 ----------------
@pytest.fixture
def audit_file(tmp_path, monkeypatch):
    s = json.loads(th.settings_path().read_text(encoding="utf-8"))
    s["logging"]["path"] = str(tmp_path / "audit.jsonl")
    p = tmp_path / "s.json"
    p.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("TOOL_SETTINGS_PATH", str(p))
    monkeypatch.delenv("TOOL_AUDIT_PATH", raising=False)  # 설정 파일의 path가 쓰이는지 확인
    return tmp_path / "audit.jsonl"


def _lines(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def test_middleware_allows_and_logs(audit_file):
    mw = th.tool_hook_middleware("main")
    req = SimpleNamespace(tool_call={"name": "call_db_agent", "args": {"task": "수율", "api_key": "sk-ant-xxx"}, "id": "c1"})
    with request_context("tr-t1", 0, "main", PROC):
        out = mw.wrap_tool_call(req, lambda r: "실행됨")
    assert out == "실행됨"
    e = _lines(audit_file)[-1]
    assert (e["decision"], e["outcome"], e["dept"], e["trace_id"]) == ("allow", "ok", "공정설계", "tr-t1")
    assert "sk-ant" not in e["args"] and "***" in e["args"]


def test_middleware_denies_without_running(audit_file):
    mw = th.tool_hook_middleware("main")
    ran = []
    req = SimpleNamespace(tool_call={"name": "call_codegen_agent", "args": {"task": "인터록"}, "id": "c2"})
    with request_context("tr-t2", 0, "main", CIRCUIT):
        out = mw.wrap_tool_call(req, lambda r: ran.append(1))
    assert not ran and out.status == "error" and "[권한 없음]" in out.content and out.tool_call_id == "c2"
    e = _lines(audit_file)[-1]
    assert e["decision"] == "deny" and e["user_id"] == "circuit01" and "outcome" not in e


def test_long_args_truncated(audit_file):
    with request_context("tr-t3", 0, "db", PROC):
        th.guarded_run("db", "run_sql", {"sql": "SELECT " + "x," * 500}, lambda: "ok")
    assert "…(+" in _lines(audit_file)[-1]["args"]


def test_agent_blocked():
    s = th.load_settings()
    assert th.agent_blocked("인사", "db", s) and th.agent_blocked("인사", "analysis", s)
    assert th.agent_blocked("회로설계", "codegen", s) and not th.agent_blocked("회로설계", "db", s)
    assert not th.agent_blocked("공정설계", "codegen", s) and not th.agent_blocked(None, "db", s)
    assert th.agent_blocked("영업", "db", s)  # 목록에 없는 부서
    partial = {"departments": {"d": {"allow": ["db:*"], "deny": ["db:run_sql:*DELETE*"]}}}
    assert not th.agent_blocked("d", "db", partial)  # 인자 패턴 금지는 '일부'라 입구에서 막지 않음


def _app_client(handler):
    from fastapi.testclient import TestClient

    from contracts.server import make_app
    return TestClient(make_app("db", handler))


def _invoke(client, dept):
    body = {"task": "t", "trace_id": "tr-srv", "depth": 1}
    if dept:
        body["user"] = {"user_id": "u", "dept": dept}
    return client.post("/v1/invoke", json=body).json()


def test_server_blocks_at_entry_without_calling_handler():
    from contracts.schemas import AgentResponse

    called = []
    c = _app_client(lambda req: called.append(1) or AgentResponse.ok("x"))  # 불리면 안 된다
    r = _invoke(c, "인사")
    assert (r["status"], r["error_kind"], r["error"]) == ("error", "not_allowed", th.DENIED_MESSAGE) and not called


def test_server_normalizes_mid_run_denial():
    from contracts.schemas import AgentResponse

    def handler(req):  # LLM이 거부를 '정보 부족' 문장으로 바꿔 답한 상황
        ran, _ = th.guarded_run("db", "drop_everything", {}, lambda: None)
        assert not ran
        return AgentResponse.fail("run_sql 권한이 없어 정보가 부족합니다", kind="missing_info", missing=["권한"])

    r = _invoke(_app_client(handler), "공정설계")
    assert (r["error_kind"], r["error"]) == ("not_allowed", th.DENIED_MESSAGE) and "run_sql" not in r["error"]
    ok = _invoke(_app_client(lambda req: AgentResponse.ok("fine")), "공정설계")
    assert ok["status"] == "ok"


def test_user_propagates_to_sub_agent():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"status": "ok", "result": "x"})

    with request_context("tr-t4", 0, "main", CIRCUIT):
        call_agent("db", "수율", transport=httpx.MockTransport(handler))
    assert seen["user"] == {"user_id": "circuit01", "dept": "회로설계"}
