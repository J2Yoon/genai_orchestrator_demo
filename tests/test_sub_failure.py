"""하위 호출 실패를 정확히 전달 (LLM 없음) — docs/sub_failure_plan.md. B47: 시스템 오류가 정보 부족으로 둔갑 / B48: 내부 오류 문자열 노출."""
import httpx
import pytest

from agents.analysis_agent import handler as ah
from agents.analysis_agent import state as ast
from agents.analysis_agent import tools as at
from agents.main_agent import answer_check as ac
from contracts import client
from contracts.context import request_context
from contracts.log_utils import read_events
from contracts.schemas import AgentResponse

RAW = "db agent에 연결하지 못했습니다 ([WinError 10061] 대상 컴퓨터에서 연결을 거부했으므로 연결하지 못했습니다). 프로세스가 떠 있는지 확인하세요."
DOWN = AgentResponse.fail(RAW, code="AGENT_DOWN")
TABLE = AgentResponse.ok("[조건] x\n```csv\na,b\n1,2\n```")


# ---------------- B48: LLM에 주는 실패 문장 ----------------
def test_system_error_text_is_user_facing():
    t = client.format_for_llm(DOWN, "db")
    assert t.startswith("[시스템 오류] DB agent 서버에 연결하지 못했습니다")
    for leak in ("WinError", "10061", "프로세스가 떠", "AGENT_DOWN"):
        assert leak not in t, leak
    assert "덧붙이지 않는다" in t and "다시 보내지 않는다" in t


def test_cause_from_below_is_used_and_other_kinds_unchanged():
    up = AgentResponse.fail("analysis agent 내부 오류: TypeError: x", code="DB_TIMEOUT")
    up.caused_by = {"agent": "db", "error_code": "DB_TIMEOUT", "error_http": None}
    t = client.format_for_llm(up, "analysis")
    assert "DB 쿼리가 제한 시간 안에 끝나지 않았습니다" in t and "TypeError" not in t and "내부 오류" not in t
    miss = AgentResponse.fail("어떤 제품인지 필요합니다. 후보: D1X-8G", kind="missing_info", missing=["제품"])
    assert client.format_for_llm(miss, "db") == "[정보 부족] 어떤 제품인지 필요합니다. 후보: D1X-8G\n빠진 항목: 제품"  # 사용자에게 전할 내용 — 그대로
    deny = AgentResponse.fail("이 부서는 분석을 쓸 수 없습니다", kind="not_allowed")
    assert client.format_for_llm(deny, "analysis").startswith("[처리 불가] 이 부서는")
    never = AgentResponse.fail("지원하지 않는 기능", code="AGENT_HTTP", http=501)
    assert "다시 호출하지 않는다" in client.format_for_llm(never, "db")  # 다시 해도 같은 오류


def test_raw_error_goes_to_call_log_only(tmp_shared):
    def refuse(request):
        raise httpx.ConnectError("[WinError 10061] refused")

    with request_context("tr-00000000s1", 0, "main"):
        resp = client.call_agent("db", "수율 조회", transport=httpx.MockTransport(refuse))
    assert resp.error_code == "AGENT_DOWN" and "WinError" not in client.format_for_llm(resp, "db")
    log = list(read_events("main", event="call", trace_id="tr-00000000s1"))[-1]
    assert "WinError 10061" in log["error"] and log["error_code"] == "AGENT_DOWN"  # 원문은 로그에 (관리자용)


# ---------------- B47: 분석 agent ----------------
@pytest.fixture
def s():
    with ast.analysis_state("tr-00000000s2") as state:
        yield state


def test_unreachable_db_is_called_once(s, monkeypatch):
    calls = []
    monkeypatch.setattr(at, "call_agent", lambda *a, **k: calls.append(1) or DOWN)
    first = at.call_db_agent_impl("챔버별 수율")
    assert "[시스템 오류]" in first and "[중단] DB에 연결할 수 없어" in first and "WinError" not in first
    second = at.call_db_agent_impl("결함 유형")
    assert second.startswith("[중단] DB에 연결할 수 없어") and len(calls) == 1 and s.db_calls == 1  # 다시 부르지 않는다 (전에는 5번)
    assert s.db_unreachable == "AGENT_DOWN" and s.db_system_errors == ["AGENT_DOWN"]


def test_timeout_can_be_retried(s, monkeypatch):
    calls = []
    slow = AgentResponse.fail("db agent 응답 시간 초과(60s)", code="AGENT_TIMEOUT")
    monkeypatch.setattr(at, "call_agent", lambda *a, **k: calls.append(1) or slow)
    at.call_db_agent_impl("넓은 범위")
    at.call_db_agent_impl("좁은 범위")
    assert len(calls) == 2 and not s.db_unreachable and s.db_system_errors == ["AGENT_TIMEOUT", "AGENT_TIMEOUT"]  # 조건을 바꾸면 될 수 있다


def test_response_kind_is_decided_by_failure_record(s, monkeypatch):
    monkeypatch.setattr(at, "call_agent", lambda *a, **k: DOWN)
    at.call_db_agent_impl("챔버별 수율")
    for text in ("[정보 부족] 데이터를 가져오지 못했습니다. 기간을 알려 주세요", "[시스템 오류] 조회 불가", ""):  # LLM이 뭐라고 쓰든
        r = ah.build_response(s, text)
        assert (r.status, r.error_kind, r.error_code) == ("error", "system", "AGENT_DOWN"), text
        assert "WinError" not in (r.error or "")


def test_missing_info_without_sub_failure_is_unchanged(s):
    r = ah.build_response(s, "[정보 부족] 어떤 설비인지 필요합니다")
    assert r.error_kind == "missing_info"  # 하위 실패가 없으면 진짜 되묻기


def test_partial_data_keeps_answer(s, monkeypatch):
    replies = iter([TABLE, DOWN])
    monkeypatch.setattr(at, "call_agent", lambda *a, **k: next(replies))
    at.call_db_agent_impl("챔버별 수율")
    at.call_db_agent_impl("결함 유형")
    r = ah.build_response(s, "결론: x\n핵심 수치: y\n근거: z\n가정과 한계: 일부 데이터를 조회하지 못함")
    assert r.status == "ok"  # 받은 데이터로 낸 답은 살린다 — '확인할 점'에 표시(handler가 검증 메모를 붙인다)
    assert ah.build_response(s, "[정보 부족] 결함 데이터가 필요합니다").error_kind == "missing_info"  # 데이터를 받았으면 LLM의 판단을 따른다
    assert ah.build_response(s, "[시스템 오류] 더 진행할 수 없습니다").error_kind == "system"


def test_main_limits_show_partial_failure_note():
    from agents.main_agent.notes import limits
    step = {"agent": "analysis", "status": "ok", "notes": [{"kind": "검증", "text": "일부 데이터를 조회하지 못했습니다 (DB agent 서버에 연결하지 못했습니다)"}]}
    out = limits([step])
    assert out and out[0]["kind"] == "검증" and "받은 데이터만으로" in out[0]["text"]


# ---------------- 내부 문자열 검사 (Main 답 대조) ----------------
LEAK = "DB agent 서버(`[WinError 10061]` — 연결 거부)가 정상 상태인지 담당 팀에 확인해 주세요."
CLEAN = "DB agent 서버에 연결하지 못했습니다. 잠시 후 다시 시도해 주세요."


def test_internal_strings_detected():
    assert ac.internal_issues(LEAK) == ["[WinError 10061]"]
    assert ac.internal_issues("TypeError: x 가 발생, http://127.0.0.1:3701 확인, HTTP 503") == ["TypeError", "127.0.0.1", ":3701", "HTTP 503"]
    assert ac.internal_issues(CLEAN) == [] and ac.internal_issues("수율은 90.85%이고 ETCH-02 CH-B, 2026-11-16 10:12 알람") == []
    assert ac.internal_issues("HTTP 503이 뭐예요? → HTTP 503은 …", "HTTP 503이 뭐예요?") == []  # 사용자가 직접 물은 것은 제외


def test_internal_strings_are_repaired():
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage
    steps = [{"agent": "db", "status": "system", "task": "수율 조회", "output": "[시스템 오류] …"}]
    r = ac.run(LEAK, steps, [], "수율 알려줘", model=GenericFakeChatModel(messages=iter([AIMessage(content=CLEAN)])))
    assert r["repaired"] and r["answer"] == CLEAN and r["before"]["internal"] == ["[WinError 10061]"] and r["internal_left"] == []
    r = ac.run(LEAK, steps, [], "수율 알려줘", model=GenericFakeChatModel(messages=iter([AIMessage(content=LEAK + " Traceback")])))
    assert not r["repaired"] and r["skipped"] == "not_better" and r["internal_left"] == ["[WinError 10061]"]
    assert "[문제 3" in ac.repair_prompt(LEAK, ac.check(LEAK, steps, [], ""), steps)
