"""R1: 산출물(결과 표·분석·차트·코드) 읽기 권한 — 만든 사람 기록, 본인·같은 부서만 (LLM 없음)."""
import json

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from contracts import store
from contracts import tool_hooks as th
from contracts.context import request_context
from contracts.schemas import UserInfo

PROC_A = UserInfo(user_id="proc01", dept="공정설계")
PROC_B = UserInfo(user_id="proc02", dept="공정설계")
CIRCUIT = UserInfo(user_id="circuit01", dept="회로설계")
HR = UserInfo(user_id="hr01", dept="인사")
DF = pd.DataFrame({"x": [1, 2]})


def _save_result(user):
    with request_context("tr-r1aaaaaa", 1, "db", user):
        return store.save_result("tr-r1aaaaaa", DF)


def _load(rid, user):
    with request_context("tr-r1bbbbbb", 1, "analysis", user):
        return store.load_result(rid)


def test_meta_records_creator():
    rid = _save_result(PROC_A)
    m = store.owner(rid)
    assert (m["user_id"], m["dept"], m["kind"], m["trace_id"]) == ("proc01", "공정설계", "result", "tr-r1aaaaaa")


def test_owner_and_same_dept_can_read_others_cannot():
    rid = _save_result(PROC_A)
    assert len(_load(rid, PROC_A)) == 2  # 본인
    assert len(_load(rid, PROC_B)) == 2  # 같은 부서 (기본 설정 허용)
    for other in (CIRCUIT, HR):
        with pytest.raises(store.StoreAccessError):
            _load(rid, other)


def test_anonymous_request_can_read():  # 평가·개발 스크립트
    rid = _save_result(PROC_A)
    assert len(store.load_result(rid)) == 2  # 요청 밖 = 사용자 없음


def test_same_dept_needs_agent_permission():
    # 회로설계는 코드 생성 agent를 못 쓴다 → 같은 부서라도 코드 산출물은 못 본다
    meta = {"user_id": "circuit09", "dept": "회로설계"}
    assert not th.can_read_artifact(CIRCUIT, meta, "code").allowed
    assert th.can_read_artifact(CIRCUIT, meta, "result").allowed


def test_same_dept_sharing_can_be_turned_off():
    s = th.load_settings()
    off = {**s, "artifacts": {"same_dept_read": False}}
    meta = {"user_id": "proc01", "dept": "공정설계"}
    assert not th.can_read_artifact(PROC_B, meta, "result", off).allowed
    assert th.can_read_artifact(PROC_A, meta, "result", off).allowed


def test_no_owner_or_anonymous_owned_denied_for_users():
    assert not th.can_read_artifact(PROC_A, None, "result").allowed  # R1 이전·mock
    assert not th.can_read_artifact(PROC_A, {"user_id": None, "dept": None}, "result").allowed  # 평가가 만든 것
    assert th.can_read_artifact(None, None, "result").allowed


def test_all_kinds_guarded():
    from contracts.analysis_schema import AnalysisRecord
    from contracts.config import get_settings
    raw = json.loads((get_settings().mock_data_dir / "mock_responses" / "tr-demo-a1.json").read_text(encoding="utf-8"))
    with request_context("tr-r1cccccc", 1, "analysis", PROC_A):
        aid = store.save_analysis(AnalysisRecord.model_validate(raw))
        cid = store.save_chart("tr-r1cccccc", {"type": "bar", "x": "a", "y": ["b"], "rows": []})
        code_id, tmp = store.new_artifact_dir("tr-r1cccccc")
        (tmp / "a.cpp").write_text("int main(){}", encoding="utf-8")
        store.commit_artifact(code_id, tmp)
    with request_context("tr-r1dddddd", 1, "web", HR):
        for fn, oid in ((store.load_analysis, aid), (store.load_chart, cid), (store.artifact_dir, code_id)):
            with pytest.raises(store.StoreAccessError):
                fn(oid)
    with request_context("tr-r1eeeeee", 1, "web", PROC_A):
        assert store.load_analysis(aid).analysis_id == aid and store.artifact_dir(code_id).is_dir()


def test_denial_is_audited():
    rid = _save_result(PROC_A)
    with pytest.raises(store.StoreAccessError):
        _load(rid, HR)
    rows = [r for r in th.read_audit() if r.get("tool") == "read_artifact"]
    assert rows and rows[-1]["decision"] == "deny" and rows[-1]["user_id"] == "hr01" and rows[-1]["rule"] == "artifact:other"


def test_web_artifact_endpoint_checks_user():
    from web.app import app
    rid = _save_result(PROC_A)
    c = TestClient(app)
    assert c.get(f"/api/artifact/{rid}?user_id=proc01").json()["rows"] == 2
    assert c.get(f"/api/artifact/{rid}?user_id=hr01").status_code == 403
    assert c.get(f"/api/artifact/{rid}?user_id=nobody").status_code == 403
    assert c.get("/api/artifact/tr-none-r000000?user_id=proc01").status_code == 404


def test_codegen_reports_not_allowed_for_others_analysis():
    from agents.codegen_agent import facts as fx
    from contracts.analysis_schema import AnalysisRecord
    from contracts.config import get_settings
    raw = json.loads((get_settings().mock_data_dir / "mock_responses" / "tr-demo-a1.json").read_text(encoding="utf-8"))
    with request_context("tr-r1ffffff", 1, "analysis", PROC_A):
        aid = store.save_analysis(AnalysisRecord.model_validate(raw))
    with request_context("tr-r1gggggg", 1, "codegen", CIRCUIT):
        with pytest.raises(fx.FactsError) as e:
            fx.from_analysis(aid, None)
    assert e.value.kind == "not_allowed"
