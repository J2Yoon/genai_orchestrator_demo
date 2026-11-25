"""D4 핸들러 전체 경로 — 가짜 LLM(정해진 툴 호출 순서)으로 API 없이 검증."""
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from agents.db_agent.handler import handle
from agents.db_agent.tools import TOOLS
from contracts import store
from contracts.schemas import AgentRequest
from eval.compare import extract_frame


import pytest


@pytest.fixture(autouse=True)
def no_structurer(monkeypatch):
    """이 파일은 D4 경로(구조화 없음)만 검증한다. 구조화는 test_structurer.py."""
    monkeypatch.setenv("DB_FEATURE_STRUCTURER", "false")


class FakeToolModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):  # create_agent가 호출
        return self


def _agent(*steps):
    msgs = []
    for i, step in enumerate(steps):
        if isinstance(step, str):
            msgs.append(AIMessage(content=step))
        else:
            name, args = step
            msgs.append(AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"c{i}"}]))
    return create_agent(model=FakeToolModel(messages=iter(msgs)), tools=TOOLS, system_prompt="test")


def _req(task="q"):
    return AgentRequest(task=task, trace_id="tr-h", depth=1)


def test_small_result_inline_csv():
    agent = _agent(
        ("probe_values", {"table": "equipment", "column": "eqp_type"}),
        ("run_sql", {"sql": "SELECT eqp_id, chamber FROM equipment WHERE eqp_type = 'ETCH'"}),
        "[조건] ETCH 설비 전체",
    )
    r = handle(_req(), agent=agent)
    assert r.status == "ok" and r.result.startswith("[조건] ETCH 설비 전체")
    assert len(extract_frame(r)) == 4


def test_large_result_saved_as_result_id():
    agent = _agent(("run_sql", {"sql": "SELECT wafer_id FROM wafer WHERE lot_id LIKE 'LT111%'"}), "[조건] 11/10~19 Lot")
    r = handle(_req(), agent=agent)
    assert r.status == "ok" and r.artifacts[0].kind == "result"
    assert len(store.load_result(r.artifacts[0].id)) > 50 and "```csv" not in r.result


def test_last_successful_query_is_the_answer():
    agent = _agent(
        ("run_sql", {"sql": "SELECT COUNT(*) FROM lot"}),
        ("run_sql", {"sql": "SELECT nope FROM lot"}),
        ("run_sql", {"sql": "SELECT product_id FROM lot WHERE lot_id = 'LT1120-02'"}),
        "[조건] LT1120-02",
    )
    df = extract_frame(handle(_req(), agent=agent))
    assert df.iloc[0, 0] == "D1X-8G"


def test_safety_violation_is_not_allowed():
    agent = _agent(("run_sql", {"sql": "DELETE FROM lot"}), "삭제할 수 없습니다")
    r = handle(_req(), agent=agent)
    assert r.status == "error" and r.error_kind == "not_allowed"


def test_missing_info_and_refusal_from_llm_text():
    r = handle(_req(), agent=_agent("[정보 부족] 기간과 대상 설비가 없습니다. 후보: ETCH-01, ETCH-02"))
    assert r.error_kind == "missing_info" and "기간" in r.missing and r.error.startswith("[정보 부족]")
    r = handle(_req(), agent=_agent("[처리 불가] 레시피 변경은 할 수 없습니다"))
    assert r.error_kind == "not_allowed"


def test_retry_exhausted_is_system_error(monkeypatch):
    monkeypatch.setenv("DB_MAX_RETRIES", "1")
    agent = _agent(
        ("run_sql", {"sql": "SELECT a FROM lot"}),
        ("run_sql", {"sql": "SELECT b FROM lot"}),
        "실패",
    )
    r = handle(_req(), agent=agent)
    assert r.status == "error" and r.error_kind == "system" and "재시도 상한" in r.error
