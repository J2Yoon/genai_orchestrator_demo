"""Main이 기억으로 답하는 범위 (T6, docs/memory_answer_plan.md). LLM 없음.

- wants_requery: 사용자가 새로 조회하기를 원하나 (다시·지금·최신·갱신 …)
- is_memory_answer: 이번 턴에 하위 호출 없이 데이터 값을 말했나
- annotate: 기억 답이면 기준 시점 줄을 '앞서 HH:MM 조회한 결과'로, 규칙을 어겼으면 ⚠
"""
import re
import time

_REQUERY = re.compile(
    r"(다시|재)\s*(조회|보여|알려|확인|가져|뽑|봐|불러)|새로\s*(조회|고침|확인|불러)|최신|갱신|업데이트|업뎃|"
    r"지금\s*(은|기준|값|현재|상태|다시)|현재\s*(값|기준|상태)")
_NOT_REQUERY = re.compile(r"다시\s*말해|다시\s*한\s*번\s*설명|다시\s*정리")  # 설명을 다시 해 달라는 것 — 새 데이터가 아님
# 데이터 값으로 보이는 숫자 (ID 속 숫자는 빼려고 단위·소수점이 붙은 것만)
_VALUE = re.compile(r"\d+\.\d+|\d+\s*(%p|%|장|매|건|개|W|회|분|초|℃|nm|um|μm)")


def wants_requery(message: str) -> bool:
    m = message or ""
    return bool(_REQUERY.search(m)) and not _NOT_REQUERY.search(m)


def is_memory_answer(steps: list[dict], answer: str, status: str) -> bool:
    return status == "ok" and not steps and bool(_VALUE.search(answer or ""))


def annotate(prior, message: str, today: str, fresh_min: int, now: float | None = None) -> tuple[dict | None, dict | None]:
    """기억 답일 때 (기준 시점 줄, ⚠ 한 줄 또는 None). prior: 데이터를 마지막으로 조회한 턴(TurnRecord) 또는 None."""
    if prior is None or not prior.at:
        return None, None
    now = time.time() if now is None else now
    age = max(0, int((now - prior.at) // 60))
    base = dict(prior.freshness or {"today": today, "data": ""})
    fresh = {**base, "from_memory": True, "fetched_at": time.strftime("%H:%M", time.localtime(prior.at)), "age_min": age}
    warn = None
    if wants_requery(message) or age >= fresh_min:
        why = "새로 조회를 요청했는데" if wants_requery(message) else f"{fresh_min}분이 지난"
        warn = {"kind": "못 함", "text": f"{why} 이전 조회 결과({age}분 전)로 답했습니다 — 최신 값이 필요하면 다시 조회하세요",
                "code": "STALE_MEMORY", "retry": True, "agent": "main"}
    return fresh, warn
