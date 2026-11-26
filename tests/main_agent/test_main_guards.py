"""Main 보완 1차 (docs/main_fixes_plan.md): B40 시간 예산 → 하위 호출 타임아웃, B41 같은 세션 동시 요청 (LLM 없음)."""
import threading
import time

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from agents.main_agent import server as ms
from agents.main_agent import state as st
from agents.main_agent import tools as mt
from agents.main_agent.agent import build_agent
from agents.main_agent.prompts import SYSTEM_TEMPLATE
from contracts.config import TIMEOUTS
from contracts.schemas import AgentResponse


# ---------------- B40: 남은 예산으로 하위 호출 타임아웃 ----------------
def _spy(monkeypatch):
    calls = []
    monkeypatch.setattr(mt, "call_agent", lambda agent, task, refs, timeout=None: calls.append(timeout) or AgentResponse.ok("ok"))
    return calls


def test_plenty_of_budget_uses_agent_default(monkeypatch):
    calls = _spy(monkeypatch)
    with st.turn_state("tr-g1", ""):
        mt._call("analysis", "원인 분석")
    assert calls == [float(TIMEOUTS["analysis"])]  # 540-0-45 = 495 > 300


def test_timeout_shrinks_to_remaining_budget(monkeypatch):
    calls = _spy(monkeypatch)
    with st.turn_state("tr-g2", "") as s:
        s.started = time.perf_counter() - 300  # 300초 지남 → 남은 시간 540-300-45 = 195
        mt._call("analysis", "원인 분석")
    assert len(calls) == 1 and 190 <= calls[0] <= 196  # 300(기본)이 아니라 남은 시간


def test_no_subcall_when_budget_almost_gone(monkeypatch):
    calls = _spy(monkeypatch)
    with st.turn_state("tr-g3", "") as s:
        s.started = time.perf_counter() - 480  # 540-480-45 = 15 < 20
        out = mt._call("db", "수율")
        assert out.startswith("[중단]") and s.steps[-1].status == "blocked"
    assert calls == []


# ---------------- B41: 같은 세션 동시 요청 ----------------
class SlowModel(GenericFakeChatModel):
    """첫 요청이 처리 중인 상태를 만든다: gate가 열릴 때까지 답하지 않는다."""
    gate: object = None
    entered: object = None

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, *args, **kwargs):
        self.entered.set()
        self.gate.wait(10)
        return super()._generate(messages, *args, **kwargs)


class FakeModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def test_same_session_concurrent_request_is_busy_and_does_not_touch_memory():
    gate, entered = threading.Event(), threading.Event()
    saver = InMemorySaver()
    slow = build_agent(model=SlowModel(messages=iter([AIMessage(content="첫 답")]), gate=gate, entered=entered),
                       checkpointer=saver)
    first = {}
    t = threading.Thread(target=lambda: first.update(ms.handle_chat("첫 질문", session_id="s-busy", agent=slow)))
    t.start()
    assert entered.wait(5)

    other = build_agent(model=FakeModel(messages=iter([AIMessage(content="둘째 답")])), checkpointer=saver)
    busy = ms.handle_chat("둘째 질문", session_id="s-busy", agent=other)
    assert busy["status"] == "busy" and busy["answer"] == ms.BUSY_MESSAGE and busy["steps"] == []

    # 다른 세션은 막히지 않는다
    free = build_agent(model=FakeModel(messages=iter([AIMessage(content="다른 세션 답")])), checkpointer=InMemorySaver())
    assert ms.handle_chat("질문", session_id="s-other", agent=free)["answer"] == "다른 세션 답"

    gate.set()
    t.join(10)
    assert first["answer"] == "첫 답"
    msgs = saver.get_tuple({"configurable": {"thread_id": "s-busy"}}).checkpoint["channel_values"]["messages"]
    assert not any("둘째" in str(m.content) for m in msgs)  # busy 요청은 기억에 들어가지 않음

    # 끝난 뒤에는 같은 세션도 정상, 잠금은 남지 않는다
    after = build_agent(model=FakeModel(messages=iter([AIMessage(content="셋째 답")])), checkpointer=saver)
    assert ms.handle_chat("셋째 질문", session_id="s-busy", agent=after)["answer"] == "셋째 답"
    assert "s-busy" not in ms._session_locks


def test_lock_released_even_when_turn_fails():
    class Boom:
        def get_state(self, config):
            raise RuntimeError("x")

        def invoke(self, *a, **k):
            raise RuntimeError("boom")

        def update_state(self, *a, **k):
            pass

    ms.handle_chat("q", session_id="s-fail", agent=Boom())
    assert "s-fail" not in ms._session_locks


# ---------------- 프롬프트 ----------------
def test_prompt_describes_all_three_roles():
    first = SYSTEM_TEMPLATE.splitlines()[0]
    assert "데이터 조회" in first and "원인 분석" in first and "코드 생성" in first and "불량 분석 시스템" not in first
