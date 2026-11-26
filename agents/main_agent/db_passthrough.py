"""DB agent에는 사용자 질문을 그대로 (T5 Part 2, docs/relay_plan.md).

Main이 질문을 지시문으로 다시 쓰면 사용자가 말하지 않은 조건이 붙어 DB agent 고유의 규칙이 깨진다(B11: 기간 지어 넣기).
→ 질문 원문은 **코드가** 붙이고(LLM을 거치지 않음), Main은 지칭어·상대 날짜 **풀이(context)** 만 쓴다.
   질문에 조회가 여럿이면 이번에 맡길 부분(part)을 사용자 표현 그대로 잘라 준다.
LLM 없음.
"""
import re

ORIGINAL_HEAD = "[사용자 질문 — 원문]"
CONTEXT_HEAD = "[맥락 보충 — 지칭어·날짜 풀이]"
CLARIFY_MARK = "(되묻기에 대한 답)"
MAX_CONTEXT = 200

_SQL = re.compile(r"\b(SELECT|FROM|WHERE|JOIN|GROUP BY|ORDER BY|LIMIT)\b", re.I)
_SNAKE = re.compile(r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b")  # 내부 컬럼·테이블 이름 (wafer_id, track_in …). 설비·센서 ID는 대문자
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_RECENT = re.compile(r"최근\s*\d+\s*(일|주|개월|달)")
# 사용자 말에 시간 표현이 있나 — 있으면 Main이 그것을 날짜로 푼 것일 수 있다
_TIME_WORDS = re.compile(r"지난|이번|저번|어제|오늘|그제|그저께|최근|요즘|올해|작년|금년|분기|상반기|하반기|기간|그때|당시|동안|부터|까지|이후|이전|"
                         r"\d+\s*(일|주|개월|달|월|년|시간)|\d{1,2}\s*[/.]\s*\d{1,2}|\d{4}-\d{2}|[월화수목금토일]요일|주말|주간|월간|일별|주별|월별")


def original_question(message: str, previous_turns: list) -> str:
    """이번 사용자 메시지 + (직전 턴들이 되묻기만 하고 끝났으면) 그 원래 질문. previous_turns: Session.turns (오래된 것부터)."""
    chain: list[str] = []
    for t in reversed(previous_turns or []):
        calls = getattr(t, "calls", None) or []
        only_clarify = calls and all(c.get("status") == "missing_info" for c in calls) and not getattr(t, "cancelled", False)
        if not only_clarify:
            break
        chain.append(t.user)
    if not chain:
        return message.strip()
    lines = list(reversed(chain))
    return "\n".join([lines[0], *[f"{CLARIFY_MARK} {x}" for x in lines[1:]], f"{CLARIFY_MARK} {message.strip()}"])


def check(original: str, context: str, part: str, known_text: str = "") -> str | None:
    """규칙 위반이면 Main에게 돌려줄 문장, 아니면 None. known_text: 이 대화의 앞 지시문(이미 쓰인 날짜는 지어낸 게 아니다)."""
    context, part = (context or "").strip(), (part or "").strip()
    for name, text in (("context", context), ("part", part)):
        if _SQL.search(text) or _SNAKE.search(text):
            return (f"[차단] {name}에 SQL·테이블·컬럼 이름을 적지 말 것. 업무 용어는 사용자 표현 그대로 두면 DB agent가 해석한다. "
                    "지칭어·상대 날짜 풀이만 적어 다시 호출하라.")
    if len(context) > MAX_CONTEXT:
        return (f"[차단] context가 너무 길다({len(context)}자). 질문을 다시 쓰지 말고 지칭어·상대 날짜 풀이만 적어라 "
                "(예: '그 Lot = LT1120-02 / 지난주 = 2026-11-16 ~ 2026-11-22'). 풀 것이 없으면 비워 둔다.")
    dates = set(_DATE.findall(context))
    recent = _RECENT.search(context)
    if (dates or recent) and not _TIME_WORDS.search(original):
        new = [d for d in dates if d not in known_text]
        if new or (recent and recent.group(0) not in known_text):
            return ("[차단] 사용자가 말하지 않은 기간을 context에 넣지 말 것. 기간이 없으면 비워 두면 DB agent가 기본값을 적용하고 "
                    "[가정]으로 알려 준다. 기간 없이 다시 호출하라.")
    if part:
        words = [w for w in re.split(r"[\s,·/]+", part) if len(w) >= 2]
        hit = sum(1 for w in words if w in original or w.rstrip("을를이가은는의도만와과랑") in original)
        if words and hit / len(words) < 0.7:
            return ("[차단] part는 사용자 질문에서 이번에 맡길 부분을 **사용자 표현 그대로** 잘라 적는다. 다른 말로 바꾸거나 조건을 "
                    "더하지 말 것. 질문 전체를 맡기면 part를 비워 둔다.")
    return None


def compose(original: str, context: str = "", part: str = "") -> str:
    """DB agent로 보낼 지시문. 풀 맥락이 없으면 원문 한 줄만(머리표 없이)."""
    body = (part or "").strip() or original
    context = (context or "").strip()
    if not context:
        return body
    return f"{ORIGINAL_HEAD}\n{body}\n{CONTEXT_HEAD}\n{context}"


def display(task: str) -> str:
    """화면용: 머리표를 떼고 '원문 (풀이)'로."""
    if ORIGINAL_HEAD not in task:
        return task
    body, _, ctx = task.partition(CONTEXT_HEAD)
    body = body.replace(ORIGINAL_HEAD, "").strip()
    ctx = " / ".join(x.strip() for x in ctx.strip().splitlines() if x.strip())
    return f"{body} ({ctx})" if ctx else body
