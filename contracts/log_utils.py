"""JSON 한 줄 로그. 모든 에이전트가 같은 형식을 쓴다 (원본 8장).

위치 (R0, docs/roadmap_plan.md): 날짜별 파일 — shared/logs/<이름>/<YYYY-MM-DD>.jsonl
- 수집기가 하루치씩 옮기고, 보관 기간이 지난 날짜 파일을 통째로 지울 수 있게 (docs/data_storage_design.md 5·6절)
- 예전 위치 shared/logs/<이름>.jsonl 도 읽기에서는 함께 읽는다 (옛 기록 호환)
- 보관 기간: 운영 로그 LOG_RETENTION_DAYS(기본 14일), 감사 로그 AUDIT_RETENTION_DAYS(기본 90일).
  새 날짜 파일을 처음 만들 때 그 이름의 오래된 파일을 정리한다 (별도 정리 작업 불필요)
- 로그 쓰기 실패가 실제 작업을 막지 않는다.
"""
import json
import os
import sys
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from contracts.config import get_settings

AUDIT_NAME = "tool_audit"
_lock = threading.Lock()


def logs_dir() -> Path:
    return get_settings().shared_dir / "logs"


def retention_days(name: str) -> int:
    key, default = ("AUDIT_RETENTION_DAYS", 90) if name == AUDIT_NAME else ("LOG_RETENTION_DAYS", 14)
    try:
        return max(1, int(os.environ.get(key, default)))
    except ValueError:
        return default


def daily_path(name: str, day: date | None = None, base: Path | None = None) -> Path:
    day = day or datetime.now().date()
    return (base or logs_dir()) / name / f"{day.isoformat()}.jsonl"


def append_line(path: Path, line: str, name: str | None = None) -> None:
    """한 줄 덧붙이기. 새 날짜 파일이면 같은 이름의 보관 기간 지난 파일을 정리한다."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists()
        with _lock, open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        if new and name:
            _cleanup_folder(path.parent, retention_days(name))
    except OSError:
        pass  # 로그 실패가 작업을 막으면 안 된다


def log_event(agent: str, event: str, **fields: Any) -> None:
    rec = {"ts": round(time.time(), 3), "agent": agent, "event": event, **fields}
    line = json.dumps(rec, ensure_ascii=False, default=str)
    print(line, file=sys.stderr, flush=True)
    append_line(daily_path(agent), line, name=agent)


def _files(name: str, base: Path, since: date | None) -> list[Path]:
    out = []
    legacy = base / f"{name}.jsonl"  # R0 이전 위치
    if legacy.exists():
        out.append(legacy)
    folder = base / name
    if folder.is_dir():
        for p in sorted(folder.glob("*.jsonl")):
            try:
                d = date.fromisoformat(p.stem)
            except ValueError:
                continue
            if since is None or d >= since:
                out.append(p)
    return out


def read_events(name: str, *, since: date | None = None, event: str | None = None, trace_id: str | None = None,
                base: Path | None = None) -> Iterator[dict]:
    """그 이름의 로그를 날짜 순으로 읽는다 (옛 단일 파일 포함). 깨진 줄은 건너뛴다."""
    for p in _files(name, base or logs_dir(), since):
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event and rec.get("event") != event:
                continue
            if trace_id and rec.get("trace_id") != trace_id:
                continue
            yield rec


def read_summaries(agent: str, since_days: int | None = 3) -> dict[str, dict]:
    """trace_id → 그 agent의 마지막 summary 이벤트 (평가 실행기용)."""
    since = datetime.now().date() - timedelta(days=since_days) if since_days is not None else None
    return {r["trace_id"]: r for r in read_events(agent, since=since, event="summary") if "trace_id" in r}


def cleanup(name: str, keep_days: int | None = None, base: Path | None = None, today: date | None = None) -> int:
    """보관 기간이 지난 날짜 파일을 지운다. 반환: 지운 파일 수. 옛 단일 파일은 건드리지 않는다."""
    return _cleanup_folder((base or logs_dir()) / name, keep_days or retention_days(name), today)


def _cleanup_folder(folder: Path, keep_days: int, today: date | None = None) -> int:
    cutoff = (today or datetime.now().date()) - timedelta(days=keep_days)
    removed = 0
    if not folder.is_dir():
        return 0
    for p in folder.glob("*.jsonl"):
        try:
            if date.fromisoformat(p.stem) < cutoff:
                p.unlink()
                removed += 1
        except (ValueError, OSError):
            continue
    return removed
