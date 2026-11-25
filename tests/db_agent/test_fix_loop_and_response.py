"""D6 수정 루프(오류 종류별 처리) + D7 결과 정리(50행 경계) — 가짜 LLM."""
import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from agents.db_agent import state as st
from agents.db_agent.handler import handle
from agents.db_agent.responder import build_response
from agents.db_agent.tools import TOOLS, run_sql_impl
from contracts.schemas import AgentRequest
from eval.compare import extract_frame

HEAVY = ("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 100000000) "
         "SELECT COUNT(*) FROM c")


@pytest.fixture(autouse=True)
def no_structurer(monkeypatch):
    monkeypatch.setenv("DB_FEATURE_STRUCTURER", "false")


class FakeToolModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def _agent(*steps):
    msgs = []
    for i, step in enumerate(steps):
        if isinstance(step, str):
            msgs.append(AIMessage(content=step))
        else:
            msgs.append(AIMessage(content="", tool_calls=[{"name": step[0], "args": step[1], "id": f"c{i}"}]))
    return create_agent(model=FakeToolModel(messages=iter(msgs)), tools=TOOLS, system_prompt="t")


def _run(*steps):
    return handle(AgentRequest(task="q", trace_id="tr-fix", depth=1), agent=_agent(*steps))


# ---------------- D6: 오류 종류별 안내 ----------------
@pytest.mark.parametrize("sql,kind,hint", [
    ("SELEC * FRM lot", "syntax", "문법"),
    ("SELECT nope FROM lot", "no_such_column", "describe_table"),
    ("SELECT * FROM wafer_historyy", "no_such_table", "list_tables"),  # 오타 → 수정 가능
    ("SELECT * FROM sqlite_master", None, None),  # 시스템 테이블 → 거부
])
def test_error_kind_guidance(sql, kind, hint):
    with st.request_state("tr"):
        out = run_sql_impl(sql)
    if kind is None:
        assert out.startswith("[거부]")
    else:
        assert out.startswith("[실패:") and hint in out


def test_timeout_guidance(monkeypatch):
    monkeypatch.setenv("DB_QUERY_TIMEOUT", "1")
    with st.request_state("tr"):
        out = run_sql_impl(HEAVY)
    assert out.startswith("[실패:timeout]") and "범위" in out


def test_too_many_guidance(monkeypatch):
    monkeypatch.setenv("DB_MAX_ROWS", "100")
    with st.request_state("tr") as s:
        out = run_sql_impl("SELECT * FROM wafer")
    assert out.startswith("[실패:too_many]") and "집계" in out and s.last_ok_df is None


def test_fix_after_error_succeeds_end_to_end():
    """오류 → LLM이 고침 → 성공: 고친 결과가 답이 되고 재시도 1회가 기록된다."""
    r = _run(
        ("run_sql", {"sql": "SELECT lot_start FROM lot WHERE lot_id = 'LT1120-02'"}),
        ("describe_table", {"table": "lot"}),
        ("run_sql", {"sql": "SELECT start_time FROM lot WHERE lot_id = 'LT1120-02'"}),
        "[조건] LT1120-02",
    )
    assert r.status == "ok" and extract_frame(r).iloc[0, 0].startswith("2026-11-20")


def test_safety_violation_never_retried():
    r = _run(("run_sql", {"sql": "DROP TABLE lot"}), ("run_sql", {"sql": "SELECT * FROM lot"}), "끝")
    assert r.error_kind == "not_allowed"  # 두 번째 SELECT는 [중단]으로 막혀 결과가 없음


def test_budget_exceeded_returns_own_error(monkeypatch):
    monkeypatch.setenv("DB_REQUEST_BUDGET", "0")
    r = _run(("run_sql", {"sql": "SELECT * FROM lot"}), "끝")
    assert r.status == "error" and r.error_kind == "system" and "예산" in r.error


# ---------------- D7: 50행 경계 ----------------
@pytest.mark.parametrize("n,inline", [(50, True), (51, False)])
def test_50_row_boundary(n, inline):
    r = _run(("run_sql", {"sql": f"SELECT wafer_id FROM wafer ORDER BY wafer_id LIMIT {n}"}), "[조건] 경계")
    assert r.status == "ok" and len(extract_frame(r)) == n
    assert ("```csv" in r.result) is inline
    assert bool(r.artifacts) is (not inline)
    if not inline:
        assert "샘플 3행" in r.result and r.artifacts[0].id.startswith("tr-fix-r")


def test_sql_not_exposed_in_response():
    r = _run(("run_sql", {"sql": "SELECT product_id FROM lot WHERE lot_id = 'LT1120-02'"}), "[조건] x")
    assert "SELECT" not in r.result.upper().replace("```CSV", "")


def test_no_query_no_answer():
    with st.request_state("tr") as s:
        r = build_response(s, "그냥 설명만 함")
    assert r.status == "error" and r.error_kind == "system"
