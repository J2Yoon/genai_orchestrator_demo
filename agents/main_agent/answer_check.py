"""Main 답 대조 (docs/main_answer_check_plan.md) — 사용자가 보는 마지막 문장을 코드로 확인한다.

1. 숫자: 답의 소수가 하위 결과(이번 턴·이 대화의 앞선 결과)나 사용자 질문에 **값으로** 있는가.
   - 반올림: 근거 값을 반올림한 것 (90.91 → 90.9)   /   근거 없음: Main이 계산했거나 지어낸 값 (2.4배)
   - Main은 계산하지 않는다 — 차이·비율도 하위 결과에 있어야 한다. 사용자가 반올림을 요청했으면 반올림은 허용.
2. 실패한 단계: 성공·실패가 섞인 턴은 단계별 상태표를 주고 한 번 다시 쓰게 한다 (문장의 뜻을 코드로 판정하지 않는다).
걸리면: 도구 없는 단발 LLM 호출로 한 번 다시 쓰기 → 다시 검사 → 나아졌을 때만 채택 → 남으면 '확인할 점'에 밝힘.
"""
import re
from dataclasses import dataclass, field

_DECIMAL = re.compile(r"(?<![\w.])\d+\.\d+(?!\d|\.\d)")  # 평가 채점기·분석 agent와 같은 기준: 소수만 (정수·날짜·ID는 오탐이 많다)
_ROUND_OK = re.compile(r"반올림|어림|대략|소수\s*점?\s*(?:이하\s*)?(?:첫|둘|셋|한|두|세|\d)\s*(?:번)?\s*째?\s*자리|소수점\s*없이|정수로")
MIN_REPAIR_SECONDS = 15  # 남은 시간이 이보다 짧으면 다시 쓰지 않고 표시만
AGENT_NAME = {"db": "DB 조회", "analysis": "분석", "codegen": "코드 생성"}
STATUS_NAME = {"ok": "성공", "missing_info": "성공하지 못함: 정보 부족", "not_allowed": "성공하지 못함: 권한 없음", "system": "성공하지 못함: 오류",
               "blocked": "성공하지 못함: 실행하지 않음", "cancelled": "성공하지 못함: 취소됨"}


@dataclass
class Check:
    numbers: list[dict] = field(default_factory=list)  # [{value, kind: '반올림'|'근거 없음', near}]
    mixed: bool = False  # 성공·실패가 섞인 턴
    internal: list[str] = field(default_factory=list)  # 답에 섞인 내부 오류 문자열 (B48)

    @property
    def needs_repair(self) -> bool:
        return bool(self.numbers) or self.mixed or bool(self.internal)


# 사용자에게 보이면 안 되는 내부 문자열 (B48: 답에 '[WinError 10061]'·'서버 프로세스'가 그대로 나옴).
# 하위 호출의 오류 원문은 이제 LLM에 가지 않지만(contracts/client.py), 대화 기억의 옛 문장 등 다른 길의 안전망.
_INTERNAL = re.compile(
    r"\[?WinError\s*\d+\]?|Traceback|\bErrno\s*\d+|\b[A-Z][A-Za-z]+(?:Error|Exception)\b(?=\s*[:(])|HTTP\s?5\d\d|"
    r"127\.0\.0\.1|localhost|:\s?(?:37\d\d|8000)\b|agents\.\w+|\b(?:AGENT_DOWN|AGENT_HTTP|AGENT_TIMEOUT|BAD_CONTRACT|INTERNAL|LLM_[A-Z_]+)\b")


def internal_issues(answer: str, message: str = "") -> list[str]:
    """답에 있는 내부 문자열. 사용자가 질문에 직접 쓴 것은 뺀다."""
    out = []
    for m in _INTERNAL.finditer(answer or ""):
        s = m.group(0).strip()
        if s and s not in (message or "") and s not in out:
            out.append(s)
    return out


def _values(text: str) -> set[float]:
    return {float(n) for n in _DECIMAL.findall(text or "")}


def evidence_values(steps: list[dict], prior_texts: list[str], message: str) -> set[float]:
    """근거 숫자: 이번 턴 하위 결과 + 이 대화의 앞선 하위 결과(기억으로 답할 때) + 사용자가 질문에 쓴 숫자."""
    ev = _values(message)
    for s in steps:
        ev |= _values(s.get("output", ""))
    for t in prior_texts:
        ev |= _values(t)
    return ev


def number_issues(answer: str, evidence: set[float], message: str = "") -> list[dict]:
    """답의 소수 중 근거에 값으로 없는 것. 사용자가 반올림을 요청했으면 반올림은 문제 삼지 않는다."""
    allow_round = bool(_ROUND_OK.search(message or ""))
    out, seen = [], set()
    for n in _DECIMAL.findall(answer or ""):
        v = float(n)
        if v in evidence or n in seen:
            continue
        seen.add(n)
        d = len(n.split(".")[1])
        src = sorted(e for e in evidence if round(e, d) == v and e != v)  # 이 값을 반올림하면 n이 되는 근거 값
        if src:
            if not allow_round:
                out.append({"value": n, "kind": "반올림", "near": [f"{x:g}" for x in src[:3]]})
        else:
            out.append({"value": n, "kind": "근거 없음", "near": []})
    return out


def is_mixed(steps: list[dict]) -> bool:
    """성공한 단계와 성공하지 못한 단계가 함께 있는 턴 (B46: 실패한 요청을 '조회 완료'라고 말함)."""
    st = [s.get("status") for s in steps]
    return any(x == "ok" for x in st) and any(x != "ok" for x in st)


def check(answer: str, steps: list[dict], prior_texts: list[str], message: str) -> Check:
    ev = evidence_values(steps, prior_texts, message)
    nums = number_issues(answer, ev, message) if ev else []  # 근거가 하나도 없으면(인사·되묻기) 판단하지 않는다
    return Check(numbers=nums, mixed=is_mixed(steps), internal=internal_issues(answer, message))


def _task(step: dict) -> str:
    from agents.main_agent.db_passthrough import display
    return " ".join(display(step.get("task", "")).split())[:120]


def status_table(steps: list[dict]) -> str:
    """단계별 상태. 성공하지 못한 단계는 **하위 agent가 돌려준 사유**를 함께 준다 — 사유 없이 '결과 없음'만 주면
    검수가 '등록된 제품이 없다'를 '해당 기간 데이터가 없다'로 바꿔 쓴다(2026-11-27 실제 호출 확인에서 3회 중 3회)."""
    lines = []
    for i, s in enumerate(steps):
        line = f"{i + 1}. {AGENT_NAME.get(s.get('agent'), s.get('agent'))} — {_task(s)} → {STATUS_NAME.get(s.get('status'), s.get('status'))}"
        if s.get("status") != "ok":
            reason = " ".join(str(s.get("output") or "").split())[:240]
            if reason:
                line += f"\n   사유(하위 agent가 돌려준 그대로): {reason}"
        lines.append(line)
    return "\n".join(lines)


SYSTEM = """너는 Fab AI 어시스턴트가 사용자에게 보낼 답을 검수해 고쳐 쓰는 역할이다. 새로 조회하거나 계산하지 않는다.
아래 '문제'만 고치고, 나머지 내용·형식(제목, 표, 순서, 말투)은 그대로 둔다. 고친 답 **전체**만 출력한다(설명·머리말 없이)."""


def repair_prompt(answer: str, chk: Check, steps: list[dict]) -> str:
    parts = []
    if chk.numbers:
        lines = []
        for x in chk.numbers:
            if x["kind"] == "반올림":
                lines.append(f"- {x['value']}: 하위 결과의 값은 {', '.join(x['near'])} 이다. 반올림하지 말고 그 값을 그대로 쓴다.")
            else:
                lines.append(f"- {x['value']}: 하위 결과 어디에도 없는 숫자다(직접 계산했거나 지어낸 값). 그 숫자와 그것에 기댄 표현을 빼고, "
                             "하위 결과에 있는 값으로만 말한다.")
        parts.append("[문제 1 — 하위 결과에 없는 숫자]\n" + "\n".join(lines))
    if chk.mixed:
        parts.append("[문제 2 — 단계별 실제 상태]\n" + status_table(steps) +
                     "\n답이 이 상태와 **모순되는 곳만** 고친다: 성공하지 못한 단계를 완료·조회됨이라고 했거나, 성공한 단계의 결과를 빠뜨린 경우. "
                     "실패 이유는 위 '사유'와 같은 뜻으로 말해야 한다(예: 등록되지 않은 대상을 '기간에 데이터가 없다'로 바꾸지 않는다). "
                     "원래 답이 이미 상태·사유와 맞으면 **한 글자도 바꾸지 말고 원래 답을 그대로** 출력한다.")
    if chk.internal:
        parts.append("[문제 3 — 사용자에게 보이면 안 되는 내부 문자열]\n" + ", ".join(chk.internal) +
                     "\n오류 코드·예외 이름·내부 주소·서버/프로세스 이름을 답에서 뺀다. 무엇이 안 됐는지는 일반적인 말로만 남긴다"
                     "(예: 'DB agent 서버에 연결하지 못했습니다. 잠시 후 다시 시도해 주세요'). 원인을 추측해 덧붙이지 않는다.")
    return "\n\n".join(parts) + "\n\n[원래 답]\n" + answer


def _text(msg) -> str:
    c = getattr(msg, "content", msg)
    if isinstance(c, str):
        return c.strip()
    return "\n".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text").strip()


def run(answer: str, steps: list[dict], prior_texts: list[str], message: str, *, model=None, remaining_s: float = 999.0) -> dict:
    """반환 {answer, repaired, before: Check 요약, remaining: [확인 안 된 숫자], skipped}. model이 None이면 다시 쓰지 않고 검사만."""
    chk = check(answer, steps, prior_texts, message)
    info = {"answer": answer, "repaired": False, "skipped": "",
            "before": {"numbers": [f"{x['value']}({x['kind']})" for x in chk.numbers], "mixed": chk.mixed, "internal": chk.internal},
            "remaining": [x["value"] for x in chk.numbers], "internal_left": list(chk.internal)}
    if not chk.needs_repair:
        return info
    if model is None:
        info["skipped"] = "no_model"
        return info
    if remaining_s < MIN_REPAIR_SECONDS:
        info["skipped"] = "time"
        return info
    try:
        from contracts.llm_cache import system_message
        new = _text(model.invoke([system_message(SYSTEM, real_model=False), {"role": "user", "content": repair_prompt(answer, chk, steps)}]))
    except Exception as e:  # noqa: BLE001 - 검수가 실패해도 원래 답은 나간다
        info["skipped"] = f"error:{type(e).__name__}"
        return info
    if not new:
        info["skipped"] = "empty"
        return info
    after = check(new, steps, prior_texts, message)
    n0, n1 = len(chk.numbers) + len(chk.internal), len(after.numbers) + len(after.internal)  # 코드로 셀 수 있는 문제 수
    worse = n1 > n0 or (n1 == n0 and n0 and not chk.mixed)
    if worse:  # 고친 답이 나아지지 않았으면 원래 답을 유지한다
        info["skipped"] = "not_better"
        return info
    info.update(answer=new, repaired=True, remaining=[x["value"] for x in after.numbers], internal_left=list(after.internal))
    return info


def limit_note(remaining: list[str]) -> dict | None:
    """답 머리 '확인할 점'에 붙일 한 줄 (고쳐 쓴 뒤에도 남은 숫자)."""
    if not remaining:
        return None
    return {"kind": "검증", "text": f"답의 숫자 {', '.join(remaining[:6])} 은(는) 조회·분석 결과에서 확인되지 않았습니다 — 표와 원문 값을 확인하세요",
            "agent": "main"}
