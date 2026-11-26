"""요청 취소 (U7, docs/cancel_plan.md).

agent들은 같은 trace_id와 같은 shared/ 폴더를 쓴다 → 표시 파일 하나로 모든 agent에 취소를 알린다.
- shared/progress/<trace_id>.owner  : 요청한 사용자 (Main이 요청 시작 때 기록) — 본인만 취소 가능
- shared/progress/<trace_id>.cancel : 취소 표시 (화면의 '중단' → web /api/cancel)
각 agent는 LLM 호출·도구 실행·하위 호출 직전에 raise_if_cancelled()로 확인한다.
R4 이후(공유 저장소)엔 이 모듈 안만 바꾼다.
"""
import json
import os
import subprocess
import time
from pathlib import Path

from contracts import progress

CANCELLED_MESSAGE = "요청을 취소했습니다."
DEADLINE_MESSAGE = "[시간 초과] 호출한 쪽의 시간 예산이 끝나 작업을 멈췄다. 범위를 좁혀 다시 요청하라."


class RequestCancelled(Exception):
    """사용자가 요청을 취소했다. 서버 입구(contracts/server.py · Main)에서 'cancelled' 응답으로 바뀐다."""


class DeadlineExceeded(RequestCancelled):
    """호출자가 기다려 줄 시간(AgentRequest.time_budget_s)이 끝났다 (M-7). 서버 입구에서 system 오류 '[시간 초과]'로.
    RequestCancelled의 하위 종류라 취소와 같은 확인 지점·같은 정리 경로를 탄다."""


def deadline_passed() -> bool:
    from contracts.context import remaining_time

    rem = remaining_time()
    return rem is not None and rem <= 0


def _path(trace_id: str | None, suffix: str) -> Path | None:
    p = progress.path_for(trace_id or "")
    return p.with_suffix(suffix) if p is not None else None


def register_owner(trace_id: str, user_id: str | None) -> None:
    p = _path(trace_id, ".owner")
    if p is None or not user_id:
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(user_id, encoding="utf-8")
    except OSError:
        pass


def owner_of(trace_id: str) -> str | None:
    p = _path(trace_id, ".owner")
    try:
        return p.read_text(encoding="utf-8").strip() if p is not None and p.exists() else None
    except OSError:
        return None


def request(trace_id: str, user_id: str) -> tuple[bool, str]:
    """취소 요청. 반환 (성공, 사유). 요청한 본인만 가능."""
    p = _path(trace_id, ".cancel")
    if p is None:
        return False, "잘못된 요청 번호"
    owner = owner_of(trace_id)
    if owner is None:
        return False, "진행 중인 요청이 없습니다"
    if owner != user_id:
        return False, "본인 요청만 취소할 수 있습니다"
    try:
        p.write_text(json.dumps({"user_id": user_id, "ts": round(time.time(), 3)}), encoding="utf-8")
    except OSError as e:
        return False, f"취소 표시를 남기지 못했습니다: {e}"
    progress.emit("info", "cancel", "취소 요청 — 지금 단계가 끝나면 멈춥니다", trace_id=trace_id, agent="main", depth=0)
    return True, ""


def is_cancelled(trace_id: str | None = None) -> bool:
    if trace_id is None:
        from contracts.context import _trace_id

        trace_id = _trace_id.get()
    p = _path(trace_id, ".cancel")
    return p is not None and p.exists()


def raise_if_cancelled() -> None:
    """취소됐거나 마감이 지났으면 멈춘다 (취소가 우선)."""
    if is_cancelled():
        raise RequestCancelled(CANCELLED_MESSAGE)
    if deadline_passed():
        raise DeadlineExceeded(DEADLINE_MESSAGE)


def run_process(args: list[str], *, timeout: float, input: str | None = None, **kw) -> subprocess.CompletedProcess:
    """subprocess.run 대신 — 실행 중에도 취소를 확인하고, 취소면 프로세스 트리를 끝내고 RequestCancelled.
    시간 초과는 subprocess.run과 같이 TimeoutExpired. kw는 Popen에 그대로 (cwd, env, text, encoding …)."""
    check = checker()
    deadline = time.perf_counter() + timeout
    proc = subprocess.Popen(args, stdin=subprocess.PIPE if input is not None else None,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
    pending = input
    while True:
        try:
            out, err = proc.communicate(pending, timeout=0.5)
            return subprocess.CompletedProcess(args, proc.returncode, out, err)
        except subprocess.TimeoutExpired:
            pending = None  # 입력은 첫 호출에만 (다시 넘기면 ValueError)
            if check():
                _kill_tree(proc)
                raise_if_cancelled()  # 취소면 RequestCancelled, 마감이면 DeadlineExceeded
                raise RequestCancelled(CANCELLED_MESSAGE) from None
            if time.perf_counter() > deadline:
                _kill_tree(proc)
                raise subprocess.TimeoutExpired(args, timeout) from None


def _kill_tree(proc: subprocess.Popen) -> None:
    """cmake → ninja → g++처럼 자식이 있는 경우까지 끝낸다."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=10)
        else:
            proc.kill()
    except (OSError, subprocess.SubprocessError):
        proc.kill()
    try:
        proc.communicate(timeout=5)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass


def checker(interval: float = 0.5):
    """자주 불리는 곳(SQLite progress handler, 프로세스 대기)용 — 파일 확인을 interval초에 한 번으로 줄인다.
    마감(M-7)은 시계만 보면 되니 매번 확인한다."""
    from contracts.context import _deadline, _trace_id

    trace_id = _trace_id.get()
    deadline = _deadline.get()
    state = {"next": 0.0, "hit": False}

    def check() -> bool:
        if state["hit"]:
            return True
        if deadline is not None and time.monotonic() >= deadline:
            state["hit"] = True
            return True
        now = time.perf_counter()
        if now >= state["next"]:
            state["next"] = now + interval
            state["hit"] = is_cancelled(trace_id)
        return state["hit"]

    return check
