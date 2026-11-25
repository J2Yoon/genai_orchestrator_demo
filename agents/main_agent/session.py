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


@dataclass
class Session:
    session_id: str
    turns: list[TurnRecord] = field(default_factory=list)
    artifacts: dict[str, ArtifactNote] = field(default_factory=dict)
    clarify_streak: int = 0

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
    def record_turn(self, user: str, steps: list[dict]) -> None:
        self.turns.append(TurnRecord(
            len(self.turns), user,
            [{"agent": s["agent"], "task": s["task"], "refs": s["refs"], "status": s["status"]} for s in steps],
        ))
        asked = any(s["status"] == "missing_info" for s in steps)
        answered = any(s["status"] == "ok" for s in steps)
        self.clarify_streak = self.clarify_streak + 1 if (asked and not answered) else 0

    # ---------- LLM에 붙일 메모 ----------
    def memo(self, max_clarify: int) -> str:
        lines: list[str] = []
        arts = self.valid_artifacts()
        if arts:
            lines.append("이 대화에서 받은 산출물 (ID는 정확히 이대로 쓸 것):")
            lines += [f"- {a.kind}: {a.id} — {a.summary}" for a in arts]
        last = next((t for t in reversed(self.turns) if t.calls), None)
        if last:
            lines.append("직전에 하위 agent로 보낸 지시문 (후속 질문은 이 조건에 새 조건을 더해 완결된 지시문으로 다시 쓸 것):")
            lines += [f"- {c['agent']}: {c['task']}" for c in last.calls]
        if self.clarify_streak >= max_clarify:
            lines.append(
                f"주의: 정보 부족으로 되묻기가 {self.clarify_streak}회 이어졌다. 이번에도 정보가 부족하면 더 묻지 말고 "
                "'요청을 처리하지 못했습니다. 기간과 대상(제품·Lot·설비)을 포함해 다시 질문해 주세요.'라고 답하고 끝낸다.")
        return "\n".join(lines)


def artifact_exists(obj_id: str) -> bool:
    try:
        kind = store.kind_of(obj_id)
        if kind == "result":
            store.result_path(obj_id)
        elif kind == "analysis":
            store.load_analysis(obj_id)
        elif kind == "chart":
            store.load_chart(obj_id)
        else:
            store.artifact_dir(obj_id)
        return True
    except (store.StoreError, ValueError):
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


def reset_sessions() -> None:
    """테스트용: 메모리 캐시만 비운다(파일은 남음 → 재시작 흉내)."""
    with _lock:
        _sessions.clear()
