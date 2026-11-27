"""도구 실행 hook (docs/tool_hooks_plan.md) — H0: 설정 파일 읽기 + 실행 전 권한 판정.

규칙 형식 (config/tool_settings.json):
- "도구이름"            → 그 도구 전부
- "도구이름:인자패턴"    → 인자(JSON 문자열)가 glob 패턴과 맞을 때만 (예: "run_python:*subprocess*")
- "*"                   → 모든 도구
판정 순서: deny 규칙에 맞으면 거부 → allow 규칙에 맞으면 허용 → 아니면 default.
설정에 없는 agent는 default를 따른다. 설정 파일은 수정 시각이 바뀌면 다시 읽는다.
"""
import contextlib
import contextvars
import fnmatch
import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from contracts import progress

ROOT = Path(__file__).resolve().parent.parent
_lock = threading.Lock()
_cache: dict[str, Any] = {"path": None, "mtime": None, "data": None}


def settings_path() -> Path:
    return Path(os.environ.get("TOOL_SETTINGS_PATH", ROOT / "config" / "tool_settings.json"))


def load_settings() -> dict:
    """설정 파일을 읽는다 (수정 시각이 같으면 캐시). 파일이 없거나 깨졌으면 전부 거부하는 설정."""
    path = settings_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {"permissions": {"default": "deny"}, "_error": f"설정 파일 없음: {path}"}
    with _lock:
        if _cache["path"] == path and _cache["mtime"] == mtime:
            return _cache["data"]
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            data = {"permissions": {"default": "deny"}, "_error": f"설정 파일 읽기 실패: {e}"}
        _cache.update(path=path, mtime=mtime, data=data)
        return data


@dataclass(frozen=True)
class Decision:
    allowed: bool
    rule: str      # 맞은 규칙 (default면 "default:allow" / "default:deny")
    reason: str    # LLM과 로그에 남길 설명


def args_text(args: Any) -> str:
    if isinstance(args, str):
        return args
    try:
        return json.dumps(args, ensure_ascii=False, default=str, sort_keys=True)
    except (TypeError, ValueError):
        return str(args)


def matches(rule: str, tool: str, args: Any) -> bool:
    """도구 이름은 대소문자 구분, 인자 패턴은 구분하지 않는다 (OS와 무관하게 같은 결과)."""
    name, sep, pattern = rule.partition(":")
    if not fnmatch.fnmatchcase(tool, name):
        return False
    return not sep or fnmatch.fnmatchcase(args_text(args).lower(), pattern.lower())


def check_permission(agent: str, tool: str, args: Any = None, settings: dict | None = None) -> Decision:
    perms = (settings or load_settings()).get("permissions", {})
    default = str(perms.get("default", "deny")).lower()
    conf = perms.get(agent) or {}
    for rule in conf.get("deny", []):
        if matches(rule, tool, args):
            return Decision(False, f"deny:{rule}", f"'{agent}' agent의 '{tool}' 실행은 금지 규칙 '{rule}'에 걸렸다.")
    for rule in conf.get("allow", []):
        if matches(rule, tool, args):
            return Decision(True, f"allow:{rule}", "허용")
    if default == "allow":
        return Decision(True, "default:allow", "허용 (기본값)")
    return Decision(False, "default:deny", f"'{agent}' agent에 '{tool}' 실행 권한이 설정되어 있지 않다.")


# ---------------- H1: 부서별 권한 ----------------
ANONYMOUS = "_anonymous"


def check_department(dept: str | None, agent: str, tool: str, args: Any = None, settings: dict | None = None) -> Decision:
    """부서 규칙 'agent:도구[:인자패턴]'. dept가 None이면 '_anonymous'(사용자 없이 들어온 요청)."""
    deps = (settings or load_settings()).get("departments", {})
    key = dept or ANONYMOUS
    who = f"부서 '{dept}'" if dept else "사용자 정보 없는 요청"
    conf = deps.get(key)
    if not isinstance(conf, dict):
        if str(deps.get("default", "deny")).lower() == "allow":
            return Decision(True, "dept-default:allow", "허용 (부서 기본값)")
        return Decision(False, "dept-default:deny", f"{who}에는 도구 권한이 설정되어 있지 않다.")
    for rule in conf.get("deny", []):
        a, _, rest = rule.partition(":")
        if fnmatch.fnmatchcase(agent, a) and matches(rest or "*", tool, args):
            return Decision(False, f"dept-deny:{rule}", f"{who}은(는) '{agent}' agent의 '{tool}' 도구를 쓸 수 없다.")  # 규칙 이름은 로그(rule)에만
    for rule in conf.get("allow", []):
        a, _, rest = rule.partition(":")
        if fnmatch.fnmatchcase(agent, a) and matches(rest or "*", tool, args):
            return Decision(True, f"dept-allow:{rule}", "허용")
    return Decision(False, "dept:not-allowed", f"{who}에는 '{agent}' agent의 '{tool}' 도구 권한이 없다.")


def agent_blocked(dept: str | None, agent: str, settings: dict | None = None) -> bool:
    """이 부서가 이 agent의 도구를 하나도 쓸 수 없나 — 요청 입구에서 LLM을 부르기 전에 거절하는 데 쓴다.
    인자 패턴이 붙은 규칙은 '일부 허용'으로 보고 막지 않는다(판단은 도구 실행 때)."""
    deps = (settings or load_settings()).get("departments", {})
    conf = deps.get(dept or ANONYMOUS)
    if not isinstance(conf, dict):
        return str(deps.get("default", "deny")).lower() != "allow"
    for rule in conf.get("deny", []):
        a, _, rest = rule.partition(":")
        if fnmatch.fnmatchcase(agent, a) and rest in ("", "*"):
            return True
    return not any(fnmatch.fnmatchcase(agent, r.partition(":")[0]) for r in conf.get("allow", []))


DENIED_MESSAGE = "현재 부서 권한으로는 이 기능을 사용할 수 없습니다. 권한이 필요하면 시스템 관리자에게 문의해 주세요."

# 이번 요청에서 거부된 도구 (server.py가 응답을 not_allowed로 정리하는 데 쓴다)
_denials: "contextvars.ContextVar[list | None]" = contextvars.ContextVar("tool_denials", default=None)


@contextlib.contextmanager
def track_denials():
    token = _denials.set([])
    try:
        yield _denials.get()
    finally:
        _denials.reset(token)


def authorize(agent: str, tool: str, args: Any = None, user: Any = None, settings: dict | None = None) -> Decision:
    """부서 규칙과 agent 규칙을 둘 다 통과해야 허용. user는 UserInfo(또는 dept 속성이 있는 것) 또는 None."""
    s = settings or load_settings()
    d = check_department(getattr(user, "dept", None), agent, tool, args, s)
    if not d.allowed:
        return d
    return check_permission(agent, tool, args, s)


# ---------------- 테이블 등급 권한 (R2) ----------------
ALL_TIERS = ("summary", "raw")


def dept_allowed_tiers(user: Any, settings: dict | None = None) -> set[str]:
    """부서가 조회할 수 있는 테이블 등급. 부서 설정의 allowed_tiers (없으면 전부). 사용자 없는 요청은 전부."""
    if user is None:
        return set(ALL_TIERS)
    conf = (settings or load_settings()).get("departments", {}).get(getattr(user, "dept", None) or "")
    tiers = conf.get("allowed_tiers") if isinstance(conf, dict) else None
    return set(tiers) if tiers else set(ALL_TIERS)


def note_denial(agent: str, tool: str, rule: str, reason: str, args: Any = None) -> None:
    """도구 안에서 내린 권한 거부를 기록한다 (감사 로그·진행 표시·응답 정리). guarded_run 밖의 세부 권한(예: 원시 테이블)용."""
    from contracts.context import _trace_id, get_user

    user = get_user()
    audit({"agent": agent, "tool": tool, "trace_id": _trace_id.get(), "user_id": getattr(user, "user_id", None),
           "dept": getattr(user, "dept", None), "args": args, "decision": "deny", "rule": rule, "reason": reason})
    progress.emit("end", tool, progress.tool_label(agent, tool), "권한 없음", status="denied")
    denied = _denials.get()
    if denied is not None:
        denied.append({"tool": tool, "rule": rule})


# ---------------- 산출물 읽기 권한 (R1) ----------------
ARTIFACT_AGENT = {"result": "db", "analysis": "analysis", "chart": "analysis", "code": "codegen"}  # 그 종류를 만드는 agent


def can_read_artifact(user: Any, meta: dict | None, kind: str, settings: dict | None = None) -> Decision:
    """산출물을 읽어도 되나.
    - 사용자 정보 없는 요청(평가·개발 스크립트, agent 내부 호출 중 사용자 없음): 허용 — 도구 권한의 _anonymous 규칙과 같다
    - 만든 사람 기록이 없는 산출물(R1 이전, mock 고정 데이터): 사용자가 있는 요청에는 거부 (누구 것인지 모르면 보여 주지 않는다)
    - 본인이 만든 것: 허용
    - 같은 부서: 설정 artifacts.same_dept_read(기본 true)이고, 그 종류를 만드는 agent를 그 부서가 쓸 수 있으면 허용
    - 그 외: 거부"""
    if user is None:
        return Decision(True, "artifact:anonymous", "허용 (사용자 정보 없는 요청)")
    if not meta:
        return Decision(False, "artifact:no-owner", "만든 사람 기록이 없는 산출물이라 볼 수 없습니다.")
    uid, dept = getattr(user, "user_id", None), getattr(user, "dept", None)
    if meta.get("user_id") is None and meta.get("dept") is None:
        return Decision(False, "artifact:anonymous-owned", "사용자 정보 없이 만들어진 산출물이라 볼 수 없습니다.")
    if meta.get("user_id") == uid:
        return Decision(True, "artifact:owner", "허용 (본인)")
    s = settings or load_settings()
    share = bool(s.get("artifacts", {}).get("same_dept_read", True))
    if share and dept and meta.get("dept") == dept and not agent_blocked(dept, ARTIFACT_AGENT.get(kind, kind), s):
        return Decision(True, "artifact:same-dept", "허용 (같은 부서)")
    return Decision(False, "artifact:other", "다른 사용자의 산출물이라 볼 수 없습니다.")


# ---------------- 사용자 목록 ----------------
def users_path() -> Path:
    return Path(os.environ.get("USERS_PATH", ROOT / "config" / "users.json"))


def resolve_user(user_id: str | None):
    """서버가 user_id로 부서를 찾는다 (화면이 보낸 부서는 믿지 않음). 없는 ID면 None → 호출한 쪽이 거부."""
    from contracts.schemas import UserInfo

    try:
        data = json.loads(users_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    uid = user_id or data.get("default_user")
    u = data.get("users", {}).get(uid or "")
    return UserInfo(user_id=uid, dept=u["dept"]) if u else None


def list_users() -> list[dict]:
    try:
        data = json.loads(users_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return [{"user_id": k, "name": v.get("name", k), "dept": v.get("dept", ""), "admin": v.get("role") == "admin"}
            for k, v in data.get("users", {}).items()]


def is_admin(user_id: str | None) -> bool:
    """관리자(운영자) 여부 — config/users.json의 role=admin. 화면이 보낸 값이 아니라 서버가 사용자 목록에서 찾는다.
    추적 보기처럼 남의 질문이 보이는 화면에 쓴다. 회사에서는 사내 인증의 운영자 권한으로 바꾼다."""
    return bool(user_id) and any(u["user_id"] == user_id and u["admin"] for u in list_users())


# ---------------- 감사 로그 ----------------
_SECRET_KEY = ("key", "token", "password", "secret")


def _mask(args: Any) -> Any:
    if isinstance(args, dict):
        return {k: ("***" if any(s in str(k).lower() for s in _SECRET_KEY) else _mask(v)) for k, v in args.items()}
    if isinstance(args, list):
        return [_mask(v) for v in args]
    if isinstance(args, str) and "sk-ant-" in args:
        return "***"
    return args


def audit_target() -> Path:
    """감사 로그 위치. 폴더면 날짜별 파일(<폴더>/<YYYY-MM-DD>.jsonl, R0), .jsonl로 끝나면 그 파일 하나(테스트·옛 설정 호환).
    환경변수 TOOL_AUDIT_PATH가 설정 파일보다 우선."""
    s = load_settings().get("logging", {})
    path = Path(os.environ.get("TOOL_AUDIT_PATH") or s.get("path", "shared/logs/tool_audit"))
    return path if path.is_absolute() else ROOT / path


def audit(event: dict) -> None:
    """감사 로그 한 줄. 인자는 비밀 가리고 길이 자름. 로그 실패가 도구 실행을 막지는 않는다.
    날짜별 파일이라 수집기가 하루치씩 옮기고, 보관 기간(AUDIT_RETENTION_DAYS, 기본 90일)이 지난 파일은 자동 정리된다."""
    from contracts.log_utils import AUDIT_NAME, append_line

    limit = int(load_settings().get("logging", {}).get("max_arg_chars", 300))
    if "args" in event:
        text = args_text(_mask(event["args"]))
        event["args"] = text if len(text) <= limit else text[:limit] + f"…(+{len(text) - limit}자)"
    line = json.dumps({"ts": round(time.time(), 3), **event}, ensure_ascii=False, default=str)
    target = audit_target()
    if target.suffix == ".jsonl":
        append_line(target, line)
    else:
        append_line(target / f"{datetime.now().date().isoformat()}.jsonl", line, name=AUDIT_NAME)


def read_audit(**filters) -> list[dict]:
    """감사 로그 읽기 (날짜별 파일 + 옛 단일 파일 shared/logs/tool_audit.jsonl). filters: since, event, trace_id."""
    from contracts.log_utils import read_events

    target = audit_target()
    if target.suffix == ".jsonl":
        if not target.exists():
            return []
        return list(read_events(target.stem, base=target.parent, **filters))
    return list(read_events(target.name, base=target.parent, **filters))


def guarded_run(agent: str, tool: str, args: Any, run):
    """도구 실행 한 번을 감싼다: 권한 확인 → 실행 → 로그. 거부면 run을 부르지 않고 (False, 사유)를 돌려준다.
    반환: (실행했나, 결과 또는 거부 사유). run 안의 예외는 로그를 남기고 다시 던진다."""
    from contracts.context import _trace_id, get_user

    from contracts.cancel import raise_if_cancelled

    raise_if_cancelled()  # 취소된 요청이면 도구를 실행하지 않는다 (U7)
    user = get_user()
    base = {"agent": agent, "tool": tool, "trace_id": _trace_id.get(),
            "user_id": getattr(user, "user_id", None), "dept": getattr(user, "dept", None), "args": args}
    d = authorize(agent, tool, args, user)
    if not d.allowed:
        audit({**base, "decision": "deny", "rule": d.rule, "reason": d.reason})
        progress.emit("end", tool, progress.tool_label(agent, tool), "권한 없음", status="denied")
        denied = _denials.get()
        if denied is not None:
            denied.append({"tool": tool, "rule": d.rule})
        return False, d.reason
    progress.tool_start(agent, tool, args)  # 화면용 진행 상태 (docs/progress_plan.md)
    t0 = time.perf_counter()
    try:
        out = run()
    except Exception as e:
        ms = round((time.perf_counter() - t0) * 1000)
        audit({**base, "decision": "allow", "rule": d.rule, "outcome": "exception",
               "error": f"{type(e).__name__}: {e}"[:300], "elapsed_ms": ms})
        progress.tool_end(agent, tool, "error", ms)
        raise
    status = getattr(out, "status", None)
    outcome = "error" if status == "error" else "ok"
    ms = round((time.perf_counter() - t0) * 1000)
    audit({**base, "decision": "allow", "rule": d.rule, "outcome": outcome, "elapsed_ms": ms})
    progress.tool_end(agent, tool, outcome, ms)
    return True, out


# ---------------- LangChain 미들웨어 ----------------
import contextvars as _cv

_call_pos: "_cv.ContextVar[tuple[int, int] | None]" = _cv.ContextVar("tool_call_position", default=None)


def tool_call_position() -> tuple[int, int] | None:
    """지금 실행 중인 도구 호출의 자리 (대화 메시지 수, 그 응답 안에서 몇 번째). 한 응답의 도구 호출 여러 개는
    스레드로 동시에 실행되므로, 기록 순서를 '끝난 순서'가 아니라 'LLM이 낸 순서'로 고정할 때 쓴다 (docs/parallel_calls_plan.md)."""
    return _call_pos.get()


def _position(request, call) -> tuple[int, int] | None:
    try:
        messages = (getattr(request, "state", None) or {}).get("messages") or []
        for m in reversed(messages):
            ids = [c.get("id") for c in (getattr(m, "tool_calls", None) or [])]
            if call.get("id") in ids:
                return len(messages), ids.index(call.get("id"))
    except Exception:  # noqa: BLE001 - 순서를 못 구해도 도구는 실행한다
        pass
    return None


def tool_hook_middleware(agent: str):
    """create_agent(..., middleware=[tool_hook_middleware("db")]) — 모든 도구 호출 직전·직후에 끼어든다."""
    from langchain.agents.middleware import AgentMiddleware
    from langchain_core.messages import ToolMessage

    class ToolHookMiddleware(AgentMiddleware):
        name = f"tool_hook_{agent}"

        # LLM이 생각하는 동안의 진행 상태 (도구 사이 공백 채움).
        # before_model이 아니라 wrap_model_call을 쓴다 — before_model은 그래프 노드가 하나 더 생겨 모델 호출마다
        # recursion_limit 단계를 추가로 써서 분석 agent가 상한에 걸렸다 (B34). wrap은 노드를 늘리지 않는다.
        def wrap_model_call(self, request, handler):
            from contracts.cancel import raise_if_cancelled

            raise_if_cancelled()  # 취소면 LLM을 부르지 않는다 (U7) — 도구 오류로 삼켜져도 다음 모델 호출 전에 여기서 멈춘다
            progress.thinking(agent, list(getattr(request, "messages", []) or []))
            return handler(request)

        def wrap_tool_call(self, request, handler):
            call = request.tool_call
            _call_pos.set(_position(request, call))  # 동시에 실행돼도 LLM이 낸 순서를 알 수 있게 (이 스레드에서만 보인다)
            ran, out = guarded_run(agent, call["name"], call.get("args", {}), lambda: handler(request))
            if ran:
                return out
            return ToolMessage(content=f"[권한 없음] {out} 이 도구는 실행되지 않았다. 사용자에게 이 기능은 현재 부서 권한으로 "
                                       "쓸 수 없다고만 알려라. 내부 도구·규칙 이름이나 권한 있는 부서를 추측해 말하지 말고, "
                                       "권한 문의는 시스템 관리자에게 하라고 안내하라.",
                               tool_call_id=call["id"], name=call["name"], status="error")

    return ToolHookMiddleware()
