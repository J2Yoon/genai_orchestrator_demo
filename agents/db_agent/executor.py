"""⑤ 실행 + ⑥ 규칙 점검 (plan.md 3.4). LLM 없음.

- read-only 연결(mode=ro) + PRAGMA query_only (이중 방어)
- progress_handler로 타임아웃
- 오류를 종류별로 분류해 다음 행동을 정할 수 있게 한다
"""
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd


@dataclass
class ExecResult:
    ok: bool
    kind: str = ""  # "" | "empty" | "too_many" | "syntax" | "no_such_table" | "no_such_column" | "timeout" | "safety" | "db_error"
    message: str = ""
    df: pd.DataFrame = field(default_factory=pd.DataFrame)
    elapsed_ms: int = 0


def connect_ro(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, check_same_thread=False)
    con.execute("PRAGMA query_only = ON")
    return con


def _classify(err: str) -> str:
    e = err.lower()
    if "interrupted" in e:
        return "timeout"
    if "no such column" in e or "ambiguous column" in e:
        return "no_such_column"
    if "no such table" in e:
        return "no_such_table"
    if "syntax error" in e or "incomplete input" in e or "near " in e:
        return "syntax"
    if "readonly" in e or "read-only" in e or "query_only" in e:
        return "safety"
    return "db_error"


def run_query(db_path: Path, sql: str, params: dict | None, timeout_s: float, max_rows: int) -> ExecResult:
    """sql은 sql_guard를 통과한 것이어야 한다(LIMIT max_rows+1 적용됨)."""
    started = time.perf_counter()
    deadline = started + timeout_s
    con = connect_ro(db_path)
    con.set_progress_handler(lambda: 1 if time.perf_counter() > deadline else 0, 10_000)
    try:
        df = pd.read_sql_query(sql, con, params=params or None)
    except (sqlite3.Error, pd.errors.DatabaseError) as e:
        msg = str(e)
        cause = e.__cause__ or e.__context__
        if cause is not None and isinstance(cause, sqlite3.Error):
            msg = str(cause)
        kind = _classify(msg)
        if kind == "timeout":
            msg = f"쿼리가 {timeout_s:.0f}초 안에 끝나지 않았습니다."
        return ExecResult(False, kind, msg, elapsed_ms=round((time.perf_counter() - started) * 1000))
    finally:
        con.close()
    elapsed = round((time.perf_counter() - started) * 1000)
    if len(df) > max_rows:
        return ExecResult(False, "too_many", f"결과가 {max_rows}행을 넘습니다.", df.head(max_rows), elapsed)
    if df.empty:
        return ExecResult(True, "empty", "결과 0건", df, elapsed)
    return ExecResult(True, "", "", df, elapsed)
