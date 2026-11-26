"""요청 결과 저장 (M-4 접수·조회, docs/async_chat_plan.md).

Main이 질문을 접수하면 즉시 요청 번호를 돌려주고, 끝난 답은 여기에 남긴다 → 화면은 번호로 찾아간다.
- shared/results/<trace_id>.json : {status: running|done|error|lost, user_id, session_id, started, finished?, result?, error?}
- 진행 기록(progress)과 같은 trace_id·같은 24시간 보관. R4 이후(공유 저장소)엔 이 모듈 안만 바꾼다.
- 답 전체가 들어 있으므로 읽을 때는 요청한 본인인지 확인한다(웹 /api/result).
"""
import json
import os
import time
from pathlib import Path

from contracts import progress
from contracts.config import get_settings

KEEP_SECONDS = 24 * 3600
STATES = ("running", "done", "error", "lost")


def results_dir() -> Path:
    return get_settings().shared_dir / "results"


def path_for(trace_id: str) -> Path | None:
    p = progress.path_for(trace_id)  # 같은 형식 검사 (경로 조작 방지)
    return results_dir() / f"{trace_id}.json" if p is not None else None


def write(trace_id: str, record: dict) -> None:
    """원자적으로 쓴다(임시 파일 → 바꾸기) — 읽는 쪽이 반쯤 쓴 파일을 보지 않게."""
    p = path_for(trace_id)
    if p is None:
        raise ValueError(f"잘못된 trace_id: {trace_id}")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, default=str), encoding="utf-8")
    os.replace(tmp, p)
    _prune(p.parent)


def update(trace_id: str, **fields) -> None:
    rec = read(trace_id) or {}
    rec.update(fields)
    write(trace_id, rec)


def read(trace_id: str) -> dict | None:
    p = path_for(trace_id)
    if p is None or not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def mark_running_lost() -> int:
    """Main 기동 시: 'running'으로 남은 요청은 이전 프로세스와 함께 사라졌다 → 'lost'. 바꾼 개수."""
    d = results_dir()
    n = 0
    for p in d.glob("*.json") if d.exists() else []:
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if rec.get("status") == "running":
            rec.update(status="lost", finished=time.time())
            write(p.stem, rec)
            n += 1
    return n


def _prune(d: Path) -> None:
    cutoff = time.time() - KEEP_SECONDS
    for p in d.glob("*.json"):
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink()
        except OSError:
            pass
