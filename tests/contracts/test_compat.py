"""계약 버전 대조 (docs/compat_check_plan.md) — agent별 저장소 분리 대비."""
import httpx
import pytest
from fastapi.testclient import TestClient

from contracts import compat
from contracts.client import call_agent
from contracts.schemas import CONTRACT_VERSION, AgentRequest, AgentResponse
from contracts.server import make_app


@pytest.fixture(autouse=True)
def _reset():
    from contracts.context import request_context

    compat.reset()
    with request_context("compat-t", 0, "main", None):
        yield
    compat.reset()


def _major(delta: int) -> str:
    a, b, c = compat.parse(CONTRACT_VERSION)
    return f"{a + delta}.{b}.{c}"


def test_check_rules():
    assert compat.check(CONTRACT_VERSION) == "ok"
    a, b, c = compat.parse(CONTRACT_VERSION)
    assert compat.check(f"{a}.{b + 1}.0") == "warn"
    assert compat.check(f"{a}.{b}.{c + 1}") == "warn"
    assert compat.check(_major(1)) == "block"
    assert compat.check(None) == "unknown"
    assert compat.check("abc") == "unknown"
    assert compat.parse("1.10") == (1, 10, 0)


def test_unknown_fields_ignored():
    """상대가 새 MINOR에서 선택 칸을 추가해도 이쪽 복사본이 깨지지 않는다."""
    r = AgentResponse.model_validate({"status": "ok", "result": "x", "new_field_from_future": 1, "contract": "1.99.0"})
    assert r.result == "x"
    q = AgentRequest.model_validate({"task": "t", "trace_id": "t1", "brand_new": True})
    assert q.contract is None


def _transport(body: dict):
    return httpx.MockTransport(lambda req: httpx.Response(200, json=body))


def test_client_blocks_major_mismatch():
    resp = call_agent("db", "x", transport=_transport({"status": "ok", "result": "r", "contract": _major(1)}))
    assert resp.status == "error" and resp.error_code == "CONTRACT_MISMATCH"
    assert compat.seen()["db"]["verdict"] == "block"


def test_client_block_beats_shape_error():
    """MAJOR가 바뀌어 형식까지 달라도 '형식 오류'가 아니라 원인이 분명한 버전 불일치로."""
    resp = call_agent("db", "x", transport=_transport({"state": "done", "contract": _major(1)}))
    assert resp.error_code == "CONTRACT_MISMATCH"


def test_client_minor_and_old_pass():
    a, b, _ = compat.parse(CONTRACT_VERSION)
    r1 = call_agent("db", "x", transport=_transport({"status": "ok", "result": "r", "contract": f"{a}.{b + 1}.0"}))
    r2 = call_agent("analysis", "x", transport=_transport({"status": "ok", "result": "r"}))  # 1.10 이전 agent
    assert r1.status == r2.status == "ok"
    assert compat.seen()["db"]["verdict"] == "warn" and compat.seen()["analysis"]["verdict"] == "unknown"


def test_client_sends_version():
    sent = {}

    def handler(req):
        import json

        sent.update(json.loads(req.content))
        return httpx.Response(200, json={"status": "ok", "result": "r", "contract": CONTRACT_VERSION})

    call_agent("db", "x", transport=httpx.MockTransport(handler))
    assert sent["contract"] == CONTRACT_VERSION


def _app():
    return TestClient(make_app("db", lambda req: AgentResponse.ok("done")))


def test_server_stamps_and_rejects():
    c = _app()
    ok = c.post("/v1/invoke", json={"task": "t", "trace_id": "c1", "contract": CONTRACT_VERSION}).json()
    assert ok["status"] == "ok" and ok["contract"] == CONTRACT_VERSION
    old = c.post("/v1/invoke", json={"task": "t", "trace_id": "c2"}).json()  # 버전 없는 옛 호출자는 통과
    assert old["status"] == "ok"
    bad = c.post("/v1/invoke", json={"task": "t", "trace_id": "c3", "contract": _major(1)}).json()
    assert bad["status"] == "error" and bad["error_code"] == "CONTRACT_MISMATCH" and bad["contract"] == CONTRACT_VERSION
    assert c.get("/health").json()["contract"] == CONTRACT_VERSION


def test_probe_down_does_not_raise(monkeypatch):
    monkeypatch.setattr(httpx, "get", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("x")))
    assert compat.probe(["db"]) == {"db": {"contract": None, "verdict": "down"}}
