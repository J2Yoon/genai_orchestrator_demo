"""T1 답 머리 — 확인할 점(못 한 것·가정)과 데이터 기준 시점 (LLM 없음). docs/answer_header_plan.md"""
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from agents.main_agent import server as ms
from agents.main_agent.agent import build_agent
from agents.main_agent.notes import collect, freshness, limits
from agents.main_agent.prompts import SYSTEM_TEMPLATE


def step(agent, status="ok", output="", notes=None):
    return {"agent": agent, "task": "t", "refs": [], "status": status, "output": output, "artifacts": [],
            "elapsed_ms": 1, "notes": notes or []}


FRESH = {"kind": "시점", "text": "데이터 반영: EDS 수율 11-25 19:15까지 · 공정 이력 11-24 11:43까지", "agent": "db"}


# ---------------- ② 확인할 점 ----------------
def test_failures_become_plain_sentences():
    out = limits([step("codegen", "not_allowed"), step("analysis", "system", "[시스템 오류] [시간 초과] 호출한 쪽의…"),
                  step("db", "blocked", "[중단] 요청 시간 예산(540초)이 거의 다 되었다"), step("db", "system", "x 내부 오류")])
    texts = [o["text"] for o in out]  # 코드 없는 옛 기록은 상태·문구로 코드를 추정 (T4)
    assert texts[0] == "코드 생성: 부서 권한이 없습니다 (NOT_ALLOWED) — 권한은 시스템 관리자에게 문의하세요"
    assert texts[1].startswith("분석: 분석 agent가 시간 안에 끝나지 못했습니다 (AGENT_TIMEOUT)")
    assert texts[2].startswith("데이터 조회: 요청 시간 예산이 거의 다 되어") and "(BUDGET)" in texts[2]
    assert texts[3].startswith("데이터 조회: DB agent 내부 오류입니다 (INTERNAL)")
    assert all(o["kind"] == "못 함" for o in out)
    assert [o["retry"] for o in out] == [False, True, True, True]


def test_retry_success_is_not_reported():
    assert limits([step("db", "system", "오류"), step("db")]) == []


def test_clarify_and_cancel_have_no_limits():
    assert limits([step("db", "missing_info"), step("analysis", "cancelled")]) == []


def test_assumptions_from_successful_steps_dedup_and_cap():
    a = {"kind": "가정", "text": "기간 미지정 → 최근 7일"}
    out = limits([step("db", notes=[a]), step("analysis", notes=[a, {"kind": "조건", "text": "x"}])])
    assert out == [{"kind": "가정", "text": "기간 미지정 → 최근 7일"}]
    many = [step("db", notes=[{"kind": "가정", "text": f"가정 {i}"} for i in range(9)])]
    assert len(limits(many)) == 5


# ---------------- ③ 기준 시점 ----------------
def test_freshness_merges_parts_and_today():
    f = freshness([step("db", notes=[FRESH]),
                   step("analysis", notes=[{"kind": "시점", "text": "데이터 반영: 공정 이력 11-24 11:43까지 · 설비 이벤트 11-21 16:05까지"}])],
                  "2026-11-24")
    assert f == {"today": "2026-11-24",
                 "data": "EDS 수율 11-25 19:15까지 · 공정 이력 11-24 11:43까지 · 설비 이벤트 11-21 16:05까지"}


def test_no_freshness_without_data_steps():
    assert freshness([], "2026-11-24") is None  # 인사·거절
    assert freshness([step("db", "missing_info")], "2026-11-24") is None  # 되묻기
    assert freshness([step("codegen")], "2026-11-24") is None
    assert freshness([step("db")], "2026-11-24") == {"today": "2026-11-24", "data": ""}  # 데이터는 봤지만 시각 근거 없음


def test_freshness_not_repeated_in_how_found():
    assert all(n["kind"] != "시점" for n in collect([step("db", notes=[FRESH, {"kind": "조건", "text": "c"}])]))


# ---------------- 연결 · 프롬프트 ----------------
class FakeModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def test_chat_response_has_header_fields():
    agent = build_agent(model=FakeModel(messages=iter([AIMessage(content="안녕하세요.")])), checkpointer=InMemorySaver())
    out = ms.handle_chat("안녕", session_id="s-hdr", agent=agent)
    assert out["limits"] == [] and out["freshness"] is None


def test_prompt_asks_core_first():
    assert "첫 문단" in SYSTEM_TEMPLATE and "핵심 1~3문장" in SYSTEM_TEMPLATE
