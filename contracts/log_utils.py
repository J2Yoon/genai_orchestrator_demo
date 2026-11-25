"""JSON 한 줄 로그. 모든 에이전트가 같은 형식·위치(shared/logs/{agent}.jsonl)를 쓴다 (원본 8장)."""
import json
import sys
import time
from typing import Any

from contracts.config import get_settings


def log_event(agent: str, event: str, **fields: Any) -> None:
    rec = {"ts": round(time.time(), 3), "agent": agent, "event": event, **fields}
    line = json.dumps(rec, ensure_ascii=False, default=str)
    print(line, file=sys.stderr, flush=True)
    try:
        log_dir = get_settings().shared_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        with open(log_dir / f"{agent}.jsonl", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass  # 로그 실패가 작업을 막으면 안 된다
