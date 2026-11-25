import json

import httpx
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from contracts import store
from contracts.analysis_schema import AnalysisRecord, Threshold
from contracts.client import call_agent, format_for_llm
from contracts.config import get_settings
from contracts.context import request_context
from contracts.schemas import AgentRequest, AgentResponse, Artifact, ProgressEvent
from contracts.server import make_app

DEMO_A1 = get_settings().mock_data_dir / "mock_responses" / "tr-demo-a1.json"


# ---------------- schemas ----------------
def test_request_response_roundtrip():
    req = AgentRequest(task="t", trace_id="tr-1")
    assert req.depth == 0 and req.input_refs == []
    resp = AgentResponse.ok("done", artifacts=[Artifact(kind="result", id="tr-1-rabc", summary="s")])
    assert AgentResponse.model_validate(resp.model_dump()) == resp


def test_v10_response_still_valid():
    # 원본 v1.0 형식 응답도 그대로 파싱돼야 한다 (호환 변경)
    resp = AgentResponse.model_validate({"status": "ok", "result": "x", "result_id": None, "error": None})
    assert resp.artifacts == [] and resp.error_kind is None


def test_missing_info_prefix():
    r = AgentResponse.fail("기간이 없습니다", kind="missing_info", missing=["기간"])
    assert r.error.startswith("[정보 부족]") and r.missing == ["기간"]


def test_progress_message_limit():
    with pytest.raises(ValidationError):
        ProgressEvent(trace_id="t", agent="db", type="progress", step="x", message="가" * 41, depth=1, ts=0)


# ---------------- analysis schema ----------------
def test_demo_analysis_file_valid():
    rec = AnalysisRecord.model_validate(json.loads(DEMO_A1.read_text(encoding="utf-8")))
    assert rec.root_cause.chamber == "CH-B" and rec.thresholds[0].sensor == "RF_REFL_PWR"


@pytest.mark.parametrize(
    "kw",
    [dict(warn=20, hold=10), dict(warn=10, hold=40, recipe_usl=30), dict(warn=1, hold=2, window=3, min_hits=4)],
)
def test_threshold_rules(kw):
    with pytest.raises(ValidationError):
        Threshold(sensor="S", unit="W", **kw)


# ---------------- store ----------------
def test_result_roundtrip():
    df = pd.DataFrame({"a": range(60), "t": pd.date_range("2026-11-01", periods=60)})
    rid = store.save_result("tr-x", df)
    assert rid.startswith("tr-x-r") and store.kind_of(rid) == "result"
    back = store.load_result(rid)
    assert back.equals(df) and str(back["t"].dtype).startswith("datetime64")
    assert "60행" in store.summarize(df)


def test_analysis_and_artifact_roundtrip():
    rec = AnalysisRecord.model_validate(json.loads(DEMO_A1.read_text(encoding="utf-8")))
    store.save_analysis(rec)
    assert store.load_analysis("tr-demo-a1") == rec
    aid, tmp = store.new_artifact_dir("tr-x")
    (tmp / "a.cpp").write_text("int main(){}")
    final = store.commit_artifact(aid, tmp)
    assert store.artifact_dir(aid) == final and (final / "a.cpp").exists()


def test_missing_id_raises():
    with pytest.raises(store.StoreError):
        store.load_result("tr-none-r000000")


# ---------------- server ----------------
def _echo(req: AgentRequest) -> AgentResponse:
    return AgentResponse.ok(f"{req.trace_id}:{req.depth}:{req.task}")


def _boom(req: AgentRequest) -> AgentResponse:
    raise ValueError("bad")


def test_server_depth_and_errors():
    c = TestClient(make_app("db", _echo))
    assert c.get("/health").json()["status"] == "ok"
    over = c.post("/v1/invoke", json={"task": "x", "trace_id": "t", "depth": 3}).json()
    assert over["status"] == "error" and over["error_kind"] == "not_allowed"
    boom = TestClient(make_app("db", _boom)).post("/v1/invoke", json={"task": "x", "trace_id": "t"})
    assert boom.status_code == 200 and boom.json()["error_kind"] == "system"


# ---------------- client ----------------
def _transport_to(app):
    tc = TestClient(app)

    def handle(request: httpx.Request) -> httpx.Response:
        r = tc.post(request.url.path, content=request.content, headers={"content-type": "application/json"})
        return httpx.Response(r.status_code, content=r.content, headers=r.headers)

    return httpx.MockTransport(handle)


def test_client_propagates_trace_and_depth():
    with request_context("tr-abc", 1, "analysis"):
        resp = call_agent("db", "hello", transport=_transport_to(make_app("db", _echo)))
    assert resp.status == "ok" and resp.result == "tr-abc:2:hello"


def test_client_connect_error_becomes_system_error(monkeypatch):
    monkeypatch.setenv("DB_AGENT_URL", "http://127.0.0.1:1")
    with request_context("tr-abc", 0, "main"):
        resp = call_agent("db", "x", timeout=1)
    assert resp.status == "error" and resp.error_kind == "system"
    assert format_for_llm(resp).startswith("[시스템 오류]")
