"""D5 요청 구조화 — 코드 판정(validate)과 핸들러 분기. LLM은 가짜로 대체."""
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from agents.db_agent import structurer as sx
from agents.db_agent.handler import handle
from agents.db_agent.tools import TOOLS
from contracts.schemas import AgentRequest

TODAY = "2026-11-24"


def sr(**kw) -> sx.StructuredRequest:
    base = dict(request_type="aggregate", metric="수율", target=sx.Target(), condition_summary="요약")
    base.update(kw)
    return sx.StructuredRequest(**base)


# ---------------- validate ----------------
def test_write_is_not_allowed():
    assert sx.validate(sr(request_type="write", metric="USL 변경"), TODAY, 7).action == "not_allowed"


def test_missing_items_with_candidates():
    v = sx.validate(sr(missing=["대상"]), TODAY, 7)
    assert v.action == "missing_info" and v.missing == ["대상"] and "D1X-8G" in v.message


def test_unknown_lot_gets_candidates():
    v = sx.validate(sr(target=sx.Target(lot_id=["LT9999-01"])), TODAY, 7)
    assert v.action == "missing_info" and "Lot" in v.missing and "LT9999-01" in v.message


def test_near_candidates_for_typo():
    v = sx.validate(sr(target=sx.Target(lot_id=["LT1120-09"])), TODAY, 7)
    assert "LT1120-01" in v.message  # 같은 날짜 접두어 후보


def test_valid_targets_proceed():
    t = sx.Target(eqp_id=["ETCH-02"], chamber=["CH-B"], product_id=["D1X-8G"], step_id=["ETCH_GATE"])
    p = sx.Period(start="2026-11-16", end="2026-11-22")
    assert sx.validate(sr(target=t, period=p), TODAY, 7).action == "proceed"


def test_period_out_of_range_or_invalid():
    assert sx.validate(sr(period=sx.Period(start="2025-01-01", end="2025-01-31")), TODAY, 7).missing == ["기간"]
    assert sx.validate(sr(period=sx.Period(start="2026-11-20", end="2026-11-10")), TODAY, 7).action == "missing_info"
    assert sx.validate(sr(period=sx.Period(start="어제", end="오늘")), TODAY, 7).action == "missing_info"


def test_instruction_contains_interpretation():
    s = sr(period=sx.Period(start="2026-11-16", end="2026-11-22"), assumptions=["기간 미지정 → 최근 7일"],
           target=sx.Target(eqp_id=["ETCH-02"]))
    text = sx.to_instruction("원래 질문", s)
    assert text.startswith("원래 질문") and "2026-11-16 ~ 2026-11-22" in text and "ETCH-02" in text and "[가정]" in text


def test_default_period():
    p = sx.default_period(TODAY, 7)
    assert (p.start, p.end) == ("2026-11-17", "2026-11-23")


# ---------------- 핸들러 분기 ----------------
class FakeStructurer:
    def __init__(self, result: sx.StructuredRequest):
        self.result = result

    def with_structured_output(self, *a, **k):
        return self

    def invoke(self, _messages):
        return {"parsed": self.result, "raw": AIMessage(content="", usage_metadata={
            "input_tokens": 10, "output_tokens": 5, "total_tokens": 15}), "parsing_error": None}


class ExplodingAgent:
    def invoke(self, *a, **k):
        raise AssertionError("missing/not_allowed에서는 에이전트를 부르면 안 된다")


class FakeToolModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def _req():
    return AgentRequest(task="q", trace_id="tr-s", depth=1)


def test_handler_short_circuits_without_calling_agent():
    r = handle(_req(), agent=ExplodingAgent(), structurer_model=FakeStructurer(sr(missing=["대상"])))
    assert r.error_kind == "missing_info" and r.missing == ["대상"]
    r = handle(_req(), agent=ExplodingAgent(), structurer_model=FakeStructurer(sr(request_type="write")))
    assert r.error_kind == "not_allowed"


def test_handler_fills_condition_and_assumption_from_structurer():
    msgs = iter([
        AIMessage(content="", tool_calls=[{"name": "run_template", "args": {"name": "lot_yield", "params": {"lot_id": "LT1120-02"}}, "id": "c1"}]),
        AIMessage(content="완료"),  # LLM이 [조건]을 빠뜨린 경우
    ])
    agent = create_agent(model=FakeToolModel(messages=msgs), tools=TOOLS, system_prompt="t")
    s = sr(target=sx.Target(lot_id=["LT1120-02"]), condition_summary="LT1120-02 Lot", assumptions=["die 합계 기준"])
    r = handle(_req(), agent=agent, structurer_model=FakeStructurer(s))
    assert r.status == "ok" and r.result.startswith("[조건] LT1120-02 Lot\n[가정] die 합계 기준") and "91.34" in r.result


class BrokenStructurer(FakeStructurer):
    def invoke(self, _m):
        raise RuntimeError("api down")


def test_structurer_failure_falls_back_to_agent():
    msgs = iter([
        AIMessage(content="", tool_calls=[{"name": "run_sql", "args": {"sql": "SELECT product_id FROM lot WHERE lot_id = 'LT1120-02'"}, "id": "c1"}]),
        AIMessage(content="[조건] LT1120-02"),
    ])
    agent = create_agent(model=FakeToolModel(messages=msgs), tools=TOOLS, system_prompt="t")
    r = handle(_req(), agent=agent, structurer_model=BrokenStructurer(sr()))
    assert r.status == "ok"
