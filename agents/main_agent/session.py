"""대화(세션) 단위 상태 (plan.md 3.4). 메시지 기억은 LangGraph checkpointer가 하고,
여기서는 그와 별도로 '턴 기록'과 '산출물 목록', '되묻기 횟수'를 보관한다.

- 산출물 목록: 매 턴 사용자 메시지 앞에 메모로 붙여 LLM이 ID를 정확히 재사용하게 한다.
  저장소에서 만료된 ID는 목록에서 뺀다.
- 되묻기 횟수: 연속으로 정보 부족이 반복되면 상한 이후 더 묻지 않게 안내를 붙인다.
- 파일 보관: shared/sessions/{session_id}.json — Main을 재시작해도 이어진다 (메시지 기억은 agent.py의 SQLite).
"""
import json
import os
import re
import secrets
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from contracts import store
from contracts.config import get_settings


@dataclass
class ArtifactNote:
    kind: str
    id: str
    summary: str
    turn: int


@dataclass
class TurnRecord:
    turn: int
    user: str
    calls: list[dict]  # [{agent, task, refs, status}]
    cancelled: bool = False  # 사용자가 중단한 턴 (U7) — 이어서 처리하지 않는다
    at: float | None = None  # 이 턴에서 데이터를 조회한 시각 (T6 — 기억으로 답할 때 '언제 값인지')
    freshness: dict | None = None  # 이 턴 답의 데이터 기준 시점 (T1 형식)
    asked: bool = False  # Main이 하위 호출 없이 직접 되물은 턴 — 다음 답을 원래 질문과 합친다 (C 방식, S3)


@dataclass
class Session:
    session_id: str
    turns: list[TurnRecord] = field(default_factory=list)
    artifacts: dict[str, ArtifactNote] = field(default_factory=dict)
    clarify_streak: int = 0
    owner: str | None = None  # 이 대화를 시작한 사용자 (B43: 다른 사용자가 같은 대화 기억을 이어 쓰지 못하게). 사용자 없는 요청은 ""

    # ---------- 산출물 ----------
    def register(self, artifacts: list[dict]) -> None:
        for a in artifacts:
            self.artifacts[a["id"]] = ArtifactNote(a["kind"], a["id"], a.get("summary", ""), len(self.turns))

    def valid_artifacts(self) -> list[ArtifactNote]:
        """저장소에 아직 있는 산출물만. 만료된 것은 목록에서 제거."""
        alive = []
        for aid in list(self.artifacts):
            if artifact_exists(aid):
                alive.append(self.artifacts[aid])
            else:
                del self.artifacts[aid]
        return alive

    # ---------- 턴 ----------
    def record_turn(self, user: str, steps: list[dict], cancelled: bool = False, freshness: dict | None = None,
                    asked: bool = False) -> None:
        turn = len(self.turns)
        fetched = not cancelled and any(s["status"] == "ok" and s["agent"] in ("db", "analysis") for s in steps)
        self.turns.append(TurnRecord(
            turn, user,
            [{"agent": s["agent"], "task": s["task"], "refs": s["refs"], "status": s["status"]} for s in steps],
            cancelled, time.time() if fetched else None, freshness if fetched else None, asked and not steps,
        ))
        if cancelled:  # 취소된 턴의 중간 산출물은 다음 턴이 이어 쓰지 않게 목록에서 뺀다 (U7)
            self.artifacts = {k: v for k, v in self.artifacts.items() if v.turn != turn}
            return
        asked = any(s["status"] == "missing_info" for s in steps)
        answered = any(s["status"] == "ok" for s in steps)
        self.clarify_streak = self.clarify_streak + 1 if (asked and not answered) else 0

    def last_fetch(self) -> TurnRecord | None:
        """데이터를 마지막으로 조회한 턴 (T6)."""
        return next((t for t in reversed(self.turns) if t.at), None)

    # ---------- LLM에 붙일 메모 ----------
    def memo(self, max_clarify: int, fresh_min: int | None = None, requery: bool = False) -> str:
        lines: list[str] = []
        lf = self.last_fetch()
        if lf and fresh_min is not None:  # 기억으로 답해도 되는지 판단할 수 있게 — 앞 조회의 시각 (T6)
            age = int((time.time() - lf.at) // 60)
            lines.append(f"직전 데이터 조회: {time.strftime('%H:%M', time.localtime(lf.at))} ({age}분 전). "
                         f"{fresh_min}분이 지났거나 사용자가 다시·최신 값을 원하거나 조건이 다르면 기억으로 답하지 말고 다시 조회할 것. "
                         "기억으로 답할 때는 앞서 조회한 결과라고 밝힐 것.")
        if requery:
            lines.append("[시스템] 사용자가 새로 조회하기를 원한다 — 기억으로 답하지 말고 하위 agent를 호출할 것.")
        arts = self.valid_artifacts()
        if arts:
            lines.append("이 대화에서 받은 산출물 (ID는 정확히 이대로 쓸 것):")
            lines += [f"- {a.kind}: {a.id} — {a.summary}" for a in arts]
        if self.turns and self.turns[-1].cancelled:
            lines.append(f"직전 질문 '{self.turns[-1].user[:80]}'은 사용자가 처리 도중 취소했다(결과 없음). "
                         "사용자가 다시 요청하지 않는 한 그 작업을 이어서 하지 말 것.")
        last = next((t for t in reversed(self.turns) if t.calls and not t.cancelled), None)
        if last:
            lines.append("직전에 하위 agent로 보낸 지시문 (후속 질문은 이 조건에 새 조건을 더해 완결된 지시문으로 다시 쓸 것):")
            lines += [f"- {c['agent']}: {' '.join(_display(c['task']).split())}" for c in last.calls]
        if self.clarify_streak >= max_clarify:
            lines.append(
                f"주의: 정보 부족으로 되묻기가 {self.clarify_streak}회 이어졌다. 이번에도 정보가 부족하면 더 묻지 말고 "
                "'요청을 처리하지 못했습니다. 기간과 대상(제품·Lot·설비)을 포함해 다시 질문해 주세요.'라고 답하고 끝낸다.")
        return "\n".join(lines)


def _display(task: str) -> str:
    """DB에 세 칸 형식으로 보낸 지시문은 Main 해석만 (C 방식)."""
    from agents.main_agent.db_passthrough import display
    return display(task)


def artifact_exists(obj_id: str) -> bool:
    """있고 현재 사용자가 읽을 수 있는 산출물인가 (store가 위치·권한을 확인 — R1·R4)."""
    try:
        return store.exists(obj_id)
    except ValueError:
        return False


_sessions: dict[str, Session] = {}
_lock = threading.Lock()
_SAFE_ID = re.compile(r"[^A-Za-z0-9_-]")


def _path(session_id: str) -> Path:
    d = get_settings().shared_dir / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{_SAFE_ID.sub('_', session_id)[:80]}.json"


def _load(session_id: str) -> Session:
    p = _path(session_id)
    if not p.exists():
        return Session(session_id)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return Session(
            session_id=session_id,
            turns=[TurnRecord(**t) for t in raw.get("turns", [])],
            artifacts={k: ArtifactNote(**v) for k, v in raw.get("artifacts", {}).items()},
            clarify_streak=raw.get("clarify_streak", 0),
            owner=raw.get("owner"),
        )
    except (OSError, ValueError, TypeError):
        return Session(session_id)  # 손상된 파일은 새 세션으로


def save_session(s: Session) -> None:
    """원자적 쓰기 (임시 파일 → replace)."""
    p = _path(s.session_id)
    tmp = p.with_suffix(f".{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(asdict(s), ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def get_session(session_id: str) -> Session:
    with _lock:
        if session_id not in _sessions:
            _sessions[session_id] = _load(session_id)
        return _sessions[session_id]


def claim(session_id: str, user_id: str | None) -> str:
    """이 사용자가 쓸 세션 번호 (B43). 처음 쓰는 세션이면 이 사용자 것으로 묶고, **다른 사용자의 세션이면 새 세션**을 만든다
    — 대화 기억(checkpoint)·세션 메모가 세션 번호에 붙어 있으므로, 남의 질문·답·거절 기록을 이어받지 않게.
    주인 기록이 없는데 대화가 있는 옛 세션도 누구 것인지 모르므로 새 세션으로."""
    uid = user_id or ""
    s = get_session(session_id)
    if s.owner is None and not s.turns:
        s.owner = uid
        save_session(s)
        return session_id
    if s.owner == uid:
        return session_id
    new_id = uuid.uuid4().hex[:12]
    n = get_session(new_id)
    n.owner = uid
    save_session(n)
    return new_id


def reset_sessions() -> None:
    """테스트용: 메모리 캐시만 비운다(파일은 남음 → 재시작 흉내)."""
    with _lock:
        _sessions.clear()
