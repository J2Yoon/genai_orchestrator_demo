"""계약 버전 대조 (docs/compat_check_plan.md).

agent마다 저장소가 달라지면 contracts/ 복사본(또는 패키지 버전)이 어긋날 수 있다.
규칙: MAJOR가 다르면 호환 안 됨(block), MINOR·PATCH만 다르면 경고(warn) — 선택 칸 추가만 MINOR로 허용하기 때문.
상대가 버전을 안 보내면(1.10 이전 agent) unknown — 막지 않고 경고만.
"""
import threading

from contracts.schemas import CONTRACT_VERSION

_lock = threading.Lock()
_seen: dict[str, dict] = {}  # agent → {"contract": str|None, "verdict": str} — Main /health에 표시


def parse(v: str | None) -> tuple[int, int, int] | None:
    try:
        parts = [int(x) for x in str(v).strip().split(".")]
    except (ValueError, AttributeError):
        return None
    if not parts or v is None:
        return None
    parts += [0] * (3 - len(parts))
    return tuple(parts[:3])  # type: ignore[return-value]


def check(theirs: str | None, mine: str = CONTRACT_VERSION) -> str:
    """ok | warn | block | unknown"""
    a, b = parse(mine), parse(theirs)
    if a is None or b is None:
        return "unknown"
    if a[0] != b[0]:
        return "block"
    return "ok" if a == b else "warn"


def mismatch_message(agent: str, theirs: str | None, mine: str = CONTRACT_VERSION) -> str:
    return f"{agent} agent와 계약 버전이 맞지 않습니다 (상대 {theirs}, 나 {mine}). 두 쪽 contracts 버전을 맞춰 배포하세요."


def record(agent: str, theirs: str | None) -> str:
    """판정을 기억하고 돌려준다. 판정이 바뀔 때만 로그 (매 호출 로그 방지)."""
    verdict = check(theirs)
    with _lock:
        prev = _seen.get(agent)
        _seen[agent] = {"contract": theirs, "verdict": verdict}
    if verdict != "ok" and (prev is None or prev.get("verdict") != verdict or prev.get("contract") != theirs):
        from contracts.log_utils import log_event

        log_event("compat", "contract_" + verdict, target=agent, theirs=theirs, mine=CONTRACT_VERSION)
    return verdict


def seen() -> dict[str, dict]:
    with _lock:
        return {k: dict(v) for k, v in _seen.items()}


def reset() -> None:
    with _lock:
        _seen.clear()


def probe(agents: list[str], timeout: float = 2.0) -> dict[str, dict]:
    """기동 시 하위 agent /health로 버전 확인. 꺼져 있으면 down으로 두고(첫 호출 응답에서 다시 판정) 막지 않는다."""
    import httpx

    from contracts.config import get_settings

    out = {}
    for a in agents:
        try:
            r = httpx.get(get_settings().agent_url(a) + "/health", timeout=timeout)
            theirs = r.json().get("contract")
            out[a] = {"contract": theirs, "verdict": record(a, theirs)}
        except Exception:  # noqa: BLE001 - 기동 확인은 실패해도 계속
            out[a] = {"contract": None, "verdict": "down"}
    return out
