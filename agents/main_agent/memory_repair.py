"""끊긴 대화 기억 복구 (B38).

증상: 도구 호출 중에 Main이 끝나면(서버 재시작·배포·장애) 대화 기억에 '도구를 부르겠다'(tool_use)만 남고 그 결과(tool_result)가
없다. Claude API는 tool_use 바로 다음에 결과가 있어야 해서 400으로 거절 → 그 대화(세션)는 이후 모든 질문이 1초 만에 실패한다.
새로고침해도 같은 세션이라 풀리지 않는다.

복구: 턴을 시작하기 전에 결과 없는 도구 호출이 담긴 AI 메시지를 기억에서 지운다(같은 AI 메시지의 다른 도구 결과도 함께).
그 턴은 원래 끝나지 않았으므로 답이 없던 것으로 돌리는 게 맞다. 사용자의 질문(human 메시지)은 남긴다.
"""
from langchain_core.messages import RemoveMessage


def dangling(messages: list) -> list:
    """결과(tool 메시지)가 없는 도구 호출을 가진 AI 메시지들."""
    answered = {getattr(m, "tool_call_id", None) for m in messages if getattr(m, "type", "") == "tool"}
    return [m for m in messages if getattr(m, "type", "") == "ai"
            and any(c.get("id") not in answered for c in (getattr(m, "tool_calls", None) or []))]


def repair(agent, config: dict) -> int:
    """고친 AI 메시지 수. 상태를 못 읽으면(첫 턴 등) 0."""
    try:
        messages = agent.get_state(config).values.get("messages", [])
    except Exception:  # noqa: BLE001
        return 0
    bad = dangling(messages)
    if not bad:
        return 0
    call_ids = {c.get("id") for m in bad for c in (m.tool_calls or [])}
    removes = [RemoveMessage(id=m.id) for m in bad if m.id]
    removes += [RemoveMessage(id=m.id) for m in messages
                if getattr(m, "type", "") == "tool" and getattr(m, "tool_call_id", None) in call_ids and m.id]
    agent.update_state(config, {"messages": removes}, as_node="model")
    return len(bad)


def is_dangling_error(err: Exception) -> bool:
    return "tool_use" in str(err) and "tool_result" in str(err)
