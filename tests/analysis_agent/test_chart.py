"""차트: 분석 agent가 만들고(make_chart) 화면은 그리기만 한다."""
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from agents.analysis_agent import state as st
from agents.analysis_agent.handler import build_response
from agents.analysis_agent.tools import make_chart_impl
from agents.main_agent.session import artifact_exists
from contracts import store
from contracts.schemas import Artifact


@pytest.fixture
def s():
    with st.analysis_state("tr-ch") as state:
        df = pd.DataFrame({"day": ["2026-11-14", "2026-11-15", "2026-11-16"], "CH-A": [10.04, 9.9, 10.1],
                           "CH-B": [9.876, 13.6911, 16.15], "note": ["a", "b", "c"]})
        did = store.save_result("tr-ch", df)
        state.data[did] = st.DataItem(did, "python", "일별", 3, list(df.columns))
        state.did = did
        yield state


def test_make_chart_saves_spec_from_real_data(s):
    out = make_chart_impl(s.did, "line", "day", ["CH-A", "CH-B"], "ETCH 반사전력 일별", "W",
                          reference_lines=[{"label": "WARN", "value": 14}])
    assert out.startswith("차트 저장: tr-ch-g")
    cid = s.charts[0][0]
    c = store.load_chart(cid)
    assert c["type"] == "line" and c["y"] == ["CH-A", "CH-B"] and c["unit"] == "W"
    assert c["rows"][1]["CH-B"] == 13.69 and c["reference_lines"] == [{"label": "WARN", "value": 14.0}]
    assert artifact_exists(cid)  # Main 세션이 차트 ID를 유효한 산출물로 인식


@pytest.mark.parametrize("kw,msg", [
    (dict(chart_type="pie"), "line(추이) 또는 bar"),
    (dict(y=["nope"]), "없는 컬럼"),
    (dict(y=["note"]), "숫자 컬럼"),
    (dict(data_id="tr-x-r000000"), "data_id가 아니다"),
])
def test_make_chart_rejects(s, kw, msg):
    args = dict(data_id=s.did, chart_type="bar", x="day", y=["CH-B"], title="t")
    args.update(kw)
    assert msg in make_chart_impl(**args)


def test_chart_limit_and_size(s):
    for _ in range(2):
        make_chart_impl(s.did, "bar", "day", ["CH-B"], "t")
    assert make_chart_impl(s.did, "bar", "day", ["CH-B"], "t").startswith("[상한]")


def test_too_many_rows(s):
    big = store.save_result("tr-ch", pd.DataFrame({"i": range(600), "v": range(600)}))
    s.data[big] = st.DataItem(big, "db", "big", 600, ["i", "v"])
    assert "많다" in make_chart_impl(big, "line", "i", ["v"], "t")


def test_chart_becomes_artifact(s):
    make_chart_impl(s.did, "line", "day", ["CH-B"], "반사전력")
    r = build_response(s, "결론\n핵심 수치\n근거\n가정과 한계")
    kinds = [a.kind for a in r.artifacts]
    assert "chart" in kinds and r.artifacts[kinds.index("chart")].summary == "반사전력"


def test_web_serves_chart(s):
    from contracts.context import request_context
    from contracts.schemas import UserInfo
    from web.app import app
    df = store.load_result(s.did)
    with request_context("tr-ch", 1, "analysis", UserInfo(user_id="proc01", dept="공정설계")):  # 만든 사람 기록 (R1)
        did = store.save_result("tr-ch", df)  # 실제 흐름처럼 같은 사용자의 요청이 만든 데이터로
        s.data[did] = st.DataItem(did, "python", "일별", 3, list(s.data[s.did].columns))
        make_chart_impl(did, "bar", "day", ["CH-A", "CH-B"], "비교", "%")
    cid = s.charts[-1][0]
    r = TestClient(app).get(f"/api/artifact/{cid}?user_id=proc01")
    assert r.status_code == 200 and r.json()["kind"] == "chart" and len(r.json()["chart"]["rows"]) == 3
    assert TestClient(app).get(f"/api/artifact/{cid}?user_id=hr01").status_code == 403


def test_contract_accepts_chart_kind():
    assert Artifact(kind="chart", id="tr-x-g1", summary="s").kind == "chart"
