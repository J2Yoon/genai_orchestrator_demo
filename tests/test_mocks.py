from fastapi.testclient import TestClient

from contracts import store
from mocks.server import app_for, prepare_fixtures


def _invoke(agent: str, task: str, refs: list[str] | None = None) -> dict:
    c = TestClient(app_for(agent))
    return c.post("/v1/invoke", json={"task": task, "trace_id": "tr-t", "depth": 1, "input_refs": refs or []}).json()


def test_db_mock_match_and_default():
    assert "91.34" in _invoke("db", "LT1120-02 Lot 수율")["result"]
    d = _invoke("db", "아무거나")
    assert d["error_kind"] == "missing_info" and d["missing"]


def test_analysis_and_codegen_mock():
    a = _invoke("analysis", "지난주 수율 하락 원인 분석")
    assert "ETCH-02" in a["result"] and any(x["kind"] == "analysis" for x in a["artifacts"])
    c = _invoke("codegen", "RF 반사전력 인터록 생성", refs=["tr-demo-a1"])
    assert c["status"] == "ok" and c["artifacts"][0]["kind"] == "code"


def test_fixtures_readable():
    prepare_fixtures()
    r1 = store.load_result("tr-demo-r1")
    assert len(r1) == 700 and r1["is_bad"].sum() > 100
    bad_chb = r1[(r1.eqp_id == "ETCH-02") & (r1.chamber == "CH-B")]["is_bad"].mean()
    others = r1[~((r1.eqp_id == "ETCH-02") & (r1.chamber == "CH-B"))]["is_bad"].mean()
    assert bad_chb > 0.5 > others
    assert len(store.load_result("tr-demo-r2")) == 1100
    assert store.load_analysis("tr-demo-a1").thresholds[0].hold == 16.0
