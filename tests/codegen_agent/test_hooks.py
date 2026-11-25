"""H2: 코드 생성 agent의 DB 호출·빌드 단계에 권한 hook + 감사 로그 (LLM·컴파일러 없음)."""
import json

import pytest

from agents.codegen_agent import builder
from agents.codegen_agent import facts as fx
from agents.codegen_agent import state as st
from contracts import tool_hooks as th
from contracts.context import request_context
from contracts.schemas import AgentResponse, UserInfo

PROC = UserInfo(user_id="proc01", dept="공정설계")
CIRCUIT = UserInfo(user_id="circuit01", dept="회로설계")


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """실제 설정을 복사해 고칠 수 있게. 감사 로그는 tmp."""
    s = json.loads(th.settings_path().read_text(encoding="utf-8"))
    p = tmp_path / "s.json"
    audit = tmp_path / "audit.jsonl"
    monkeypatch.setenv("TOOL_AUDIT_PATH", str(audit))

    def write(mutate=None):
        if mutate:
            mutate(s)
        p.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setenv("TOOL_SETTINGS_PATH", str(p))
        return lambda: [json.loads(x) for x in audit.read_text(encoding="utf-8").splitlines()]

    return write


def test_db_call_allowed_and_logged(settings, monkeypatch):
    lines = settings()
    monkeypatch.setattr(fx, "call_agent", lambda target, task, **kw: AgentResponse.ok("x"))
    with request_context("tr-h2a", 1, "codegen", PROC), st.codegen_state("tr-h2a"):
        assert fx.ask_db("설비 목록").status == "ok"
    e = lines()[-1]
    assert (e["agent"], e["tool"], e["decision"], e["outcome"], e["dept"]) == ("codegen", "db_call", "allow", "ok", "공정설계")


def test_db_call_denied_for_department(settings, monkeypatch):
    lines = settings()
    called = []
    monkeypatch.setattr(fx, "call_agent", lambda *a, **kw: called.append(1))
    with request_context("tr-h2b", 1, "codegen", CIRCUIT), st.codegen_state("tr-h2b"):
        with pytest.raises(fx.FactsError) as e:
            fx.ask_db("설비 목록")
    assert e.value.kind == "not_allowed" and "[권한 없음]" in e.value.message and not called
    assert lines()[-1]["decision"] == "deny"


def test_build_step_denied_stops_without_running(settings, monkeypatch, tmp_path):
    settings(lambda s: s["permissions"]["codegen"].update(allow=["db_call", "build", "replay"]))  # test 제거
    ran = []
    monkeypatch.setattr(builder, "_exec", lambda name, *a: ran.append(name) or builder.StepResult(name, True, 0.1, "ok"))
    with request_context("tr-h2c", 1, "codegen", PROC):
        r = builder._run("test", ["x.exe"], tmp_path, 5)
        ok = builder._run("configure", ["cmake", "-S", "."], tmp_path, 5)
    assert r.denied and not r.ok and "[권한 없음]" in r.output and ran == ["configure"]
    assert ok.ok  # configure는 'build' 권한으로 판정
