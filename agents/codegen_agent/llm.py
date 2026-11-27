"""구조화 출력 LLM 호출 공통부 (요구 해석·코드 채우기). 사용량은 요청 상태에 누적한다."""
from langchain_anthropic import ChatAnthropic

from agents.codegen_agent import state as st
from contracts.config import get_settings
from contracts.llm_cache import system_message


def make_model() -> ChatAnthropic:
    # 샘플링 파라미터·강제 tool_choice는 쓰지 않는다
    return ChatAnthropic(model=get_settings().model("codegen"), max_tokens=16000, timeout=120, max_retries=1)


def structured(schema, system: str, user: str, model=None):
    llm = (model or make_model()).with_structured_output(schema, method="json_schema", include_raw=True)
    out = llm.invoke([system_message(system, real_model=model is None), {"role": "user", "content": user}])
    s = st.current()
    s.llm_calls += 1
    u = getattr(out.get("raw"), "usage_metadata", None) or {}
    s.input_tokens += u.get("input_tokens", 0)
    s.output_tokens += u.get("output_tokens", 0)
    if out.get("parsing_error") or out.get("parsed") is None:
        raise ValueError(f"구조화 출력 파싱 실패: {out.get('parsing_error')}")
    return out["parsed"]
