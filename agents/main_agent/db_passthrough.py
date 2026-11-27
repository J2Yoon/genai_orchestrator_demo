"""DB agent에 Main 해석 + 사용자 원문을 함께 (T5 Part 2 C 방식, docs/relay_c_plan.md).

- 원문만 보내면(이전 방식) 생략된 후속 질문("그 설비 A챔버는?")과 Main이 되물은 뒤의 답이 깨졌고(S2·S3),
  Main이 다시 쓴 지시문만 보내면(예전 방식) 사용자가 말하지 않은 조건이 붙었다(B11).
- 그래서 세 칸을 보낸다:
    [사용자 질문 — 원문]  코드가 붙임. 되묻기 답이면 원래 질문과 합침 (DB가 되물었든 Main이 되물었든)
    [앞 질문 — 원문]      직전에 DB를 부른 턴의 사용자 원문 (코드가 세션 기록에서)
    [Main 해석]           Main이 쓴 완결된 지시문 — 무엇을 조회할지는 이것, 조건의 근거는 원문 (DB agent 규칙)
- 코드 검사: 해석에 SQL·컬럼 이름 / 지어낸 기간(B11) / 지나치게 긴 해석
LLM 없음.
"""
import re

ORIGINAL_HEAD = "[사용자 질문 — 원문]"
PREVIOUS_HEAD = "[앞 질문 — 원문]"
INTERP_HEAD = "[Main 해석]"
CLARIFY_MARK = "(되묻기에 대한 답)"
MAX_INTERP = 300

_SQL = re.compile(r"\b(SELECT|FROM|WHERE|JOIN|GROUP BY|ORDER BY|LIMIT)\b", re.I)
_SNAKE = re.compile(r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b")  # 내부 컬럼·테이블 이름 (wafer_id, track_in …). 설비·센서 ID는 대문자
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_RECENT = re.compile(r"최근\s*\d+\s*(일|주|개월|달)")
# 사용자 말에 시간 표현이 있나 — 있으면 Main이 그것을 날짜로 푼 것일 수 있다
_TIME_WORDS = re.compile(r"지난|이번|저번|어제|오늘|그제|그저께|최근|요즘|올해|작년|금년|분기|상반기|하반기|기간|그때|당시|동안|부터|까지|이후|이전|"
                         r"\d+\s*(일|주|개월|달|월|년|시간)|\d{1,2}\s*[/.]\s*\d{1,2}|\d{4}-\d{2}|[월화수목금토일]요일|주말|주간|월간|일별|주별|월별")


def _was_clarify(t) -> bool:
    """그 턴이 되묻기만 하고 끝났나 — DB가 되물었거나(하위 호출이 정보 부족뿐), Main이 직접 되물었거나(asked)."""
    if getattr(t, "cancelled", False):
        return False
    calls = getattr(t, "calls", None) or []
    if calls:
        return all(c.get("status") == "missing_info" for c in calls)
    return bool(getattr(t, "asked", False))


def original_question(message: str, previous_turns: list) -> str:
    """이번 사용자 메시지 + (직전 턴들이 되묻기만 하고 끝났으면) 그 원래 질문. previous_turns: Session.turns (오래된 것부터)."""
    chain: list[str] = []
    for t in reversed(previous_turns or []):
        if not _was_clarify(t):
            break
        chain.append(t.user)
    if not chain:
        return message.strip()
    lines = list(reversed(chain))
    return "\n".join([lines[0], *[f"{CLARIFY_MARK} {x}" for x in lines[1:]], f"{CLARIFY_MARK} {message.strip()}"])


def block(task: str, head: str) -> str:
    """지시문에서 한 칸을 꺼낸다. 칸이 없으면 ''."""
    if head not in (task or ""):
        return ""
    rest = task.split(head, 1)[1]
    for h in (ORIGINAL_HEAD, PREVIOUS_HEAD, INTERP_HEAD):
        if h != head and h in rest:
            rest = rest.split(h, 1)[0]
    return rest.strip()


def previous_question(previous_turns: list) -> str:
    """직전에 DB를 불러 답을 받은 턴의 사용자 원문 (합쳐진 되묻기 원문이면 그대로)."""
    for t in reversed(previous_turns or []):
        if getattr(t, "cancelled", False):
            continue
        for c in reversed(getattr(t, "calls", None) or []):
            if c.get("agent") == "db" and c.get("status") == "ok":
                return block(c.get("task", ""), ORIGINAL_HEAD) or t.user
    return ""


def check(original: str, interp: str, previous: str = "", known_text: str = "") -> str | None:
    """규칙 위반이면 Main에게 돌려줄 문장, 아니면 None. known_text: 이 대화의 앞 지시문(이미 쓰인 날짜는 지어낸 게 아니다)."""
    interp = (interp or "").strip()
    if not interp:
        return "[차단] task(조회할 내용)가 비어 있다. 무엇을 조회할지 완결된 문장으로 적어 다시 호출하라."
    if _SQL.search(interp) or _SNAKE.search(interp):
        return ("[차단] task에 SQL·테이블·컬럼 이름을 적지 말 것. 업무 용어는 사용자 표현 그대로 두면 DB agent가 해석한다. "
                "고쳐서 다시 호출하라.")
    if len(interp) > MAX_INTERP:
        return (f"[차단] task가 너무 길다({len(interp)}자). 무엇을·누구의·언제를 한 문장으로만 적어 다시 호출하라.")
    dates = set(_DATE.findall(interp))
    recent = _RECENT.search(interp)
    said = f"{original}\n{previous}"
    if (dates or recent) and not _TIME_WORDS.search(said):
        new = [d for d in dates if d not in known_text]
        if new or (recent and recent.group(0) not in known_text):
            return ("[차단] 사용자가 말하지 않은 기간을 task에 넣지 말 것. 기간이 없으면 빼고 보내면 DB agent가 기본값을 적용하고 "
                    "[가정]으로 알려 준다. 기간 없이 다시 호출하라.")
    return None


def compose(original: str, interp: str, previous: str = "") -> str:
    """DB agent로 보낼 지시문 — 세 칸 (앞 질문이 없으면 두 칸)."""
    parts = [ORIGINAL_HEAD, original.strip()]
    if previous and previous.strip() and previous.strip() != original.strip():
        parts += [PREVIOUS_HEAD, previous.strip()]
    parts += [INTERP_HEAD, (interp or "").strip()]
    return "\n".join(parts)


def display(task: str) -> str:
    """화면·'어떻게 찾았나'용: Main 해석 한 문장 (칸 형식이 아니면 그대로)."""
    return block(task, INTERP_HEAD) or task
