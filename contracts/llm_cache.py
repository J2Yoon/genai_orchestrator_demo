"""프롬프트 캐싱 공통 도우미 (docs/prompt_cache_plan.md).

고정된 긴 앞부분(시스템 프롬프트·도구 설명·앞선 대화)을 캐시에서 읽게 해 응답 시간·비용을 줄인다. 답 내용은 달라지지 않는다.
- 루프 agent(create_agent): agent_middleware()를 middleware 목록에 더한다
- 단발 호출(구조화 출력): system_message()로 시스템 메시지를 만든다
- 끄기: LLM_PROMPT_CACHE=0 (사내 게이트웨이·다른 모델이 캐싱 표시를 받지 않을 때)
"""
import os

CACHE_CONTROL = {"type": "ephemeral"}  # 5분 유지 (기본). 한 요청 안의 연속 호출은 항상 해당


def enabled() -> bool:
    return os.getenv("LLM_PROMPT_CACHE", "1").strip().lower() not in ("0", "false", "no", "off")


def agent_middleware() -> list:
    """create_agent(middleware=[..., *agent_middleware()]). 가짜 모델·Anthropic이 아닌 모델에서는 조용히 건너뛴다."""
    if not enabled():
        return []
    from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware

    return [AnthropicPromptCachingMiddleware(ttl="5m", unsupported_model_behavior="ignore")]


def system_message(text: str, real_model: bool = True) -> dict:
    """단발 호출의 시스템 메시지. 실제 모델이고 캐싱이 켜져 있을 때만 캐시 표시를 붙인다(테스트의 가짜 모델에는 예전 형태 그대로)."""
    if real_model and enabled() and text:
        return {"role": "system", "content": [{"type": "text", "text": text, "cache_control": dict(CACHE_CONTROL)}]}
    return {"role": "system", "content": text}


def cache_tokens(usage: dict | None) -> tuple[int, int]:
    """LangChain usage_metadata → (캐시에서 읽은 토큰, 캐시에 새로 쓴 토큰)."""
    d = (usage or {}).get("input_token_details") or {}
    # 유지 시간(ttl)을 지정하면 쓰기 토큰이 cache_creation 대신 ephemeral_5m_input_tokens 같은 이름으로 온다
    write = int(d.get("cache_creation") or 0) or sum(int(v or 0) for k, v in d.items() if k.startswith("ephemeral_"))
    return int(d.get("cache_read") or 0), write


def cache_tokens_of(messages: list) -> tuple[int, int]:
    """agent 실행 결과 메시지 목록의 합계."""
    read = write = 0
    for m in messages or []:
        if getattr(m, "type", "") == "ai":
            r, w = cache_tokens(getattr(m, "usage_metadata", None))
            read, write = read + r, write + w
    return read, write
