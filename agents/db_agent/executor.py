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
import sqlglot
from sqlglot import exp

from contracts import cancel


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


@dataclass
class Estimate:
    """실행 전 크기 추정 (R3). 거절용이 아니라 '큰 조회'를 알리고 기록하는 용도.
    DB 종류가 바뀌면 이 추정 함수(estimate)만 그 DB용으로 바꾼다 — 회사 DB는 실제 예상 행 수를 준다."""
    full_scans: list[str] = field(default_factory=list)  # 인덱스 없이 전체를 훑는 테이블
    scan_rows: int = 0  # 그 테이블들의 행 수 합 (SQLite는 계획에 행 수를 안 주므로 테이블 크기로 근사)
    plan: list[str] = field(default_factory=list)


_table_rows: dict[tuple[str, str], int] = {}


def _rows_of(con: sqlite3.Connection, db_path: Path, table: str) -> int:
    key = (str(db_path), table)
    if key not in _table_rows:
        try:
            _table_rows[key] = int(con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
        except sqlite3.Error:
            _table_rows[key] = 0
    return _table_rows[key]


def estimate(db_path: Path, sql: str, params: dict | None = None) -> Estimate:
    """EXPLAIN QUERY PLAN으로 전체 스캔 테이블을 찾고 행 수로 탐색량을 근사한다. 실패하면 빈 추정."""
    alias_of: dict[str, str] = {}
    try:  # SQLite 3.36+는 계획에 별칭을 쓴다 ("SCAN f") → 별칭 → 테이블
        for t in sqlglot.parse_one(sql, read="sqlite").find_all(exp.Table):
            alias_of[t.alias_or_name.lower()] = t.name
    except Exception:  # noqa: BLE001 - 추정은 실패해도 실행을 막지 않는다
        pass
    con = connect_ro(db_path)
    try:
        rows = con.execute("EXPLAIN QUERY PLAN " + sql, params or {}).fetchall()
        plan = [str(r[-1]) for r in rows]
        scans = []
        for d in plan:
            parts = d.split()
            if len(parts) >= 2 and parts[0] == "SCAN" and "USING" not in parts and "INDEX" not in parts:
                name = parts[2] if parts[1] == "TABLE" and len(parts) > 2 else parts[1]  # 옛 형식 "SCAN TABLE x"
                scans.append(alias_of.get(name.lower(), name))
        known = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        scans = [s for s in dict.fromkeys(scans) if s in known]
        return Estimate(scans, sum(_rows_of(con, db_path, t) for t in scans), plan)
    except sqlite3.Error:
        return Estimate()
    finally:
        con.close()


def run_query(db_path: Path, sql: str, params: dict | None, timeout_s: float, max_rows: int) -> ExecResult:
    """sql은 sql_guard를 통과한 것이어야 한다(LIMIT max_rows+1 적용됨)."""
    started = time.perf_counter()
    deadline = started + timeout_s
    con = connect_ro(db_path)
    cancelled = cancel.checker()  # 긴 쿼리 도중에도 취소 확인 (U7)
    con.set_progress_handler(lambda: 1 if time.perf_counter() > deadline or cancelled() else 0, 10_000)
    try:
        df = pd.read_sql_query(sql, con, params=params or None)
    except (sqlite3.Error, pd.errors.DatabaseError) as e:
        if cancelled():
            cancel.raise_if_cancelled()  # 취소면 RequestCancelled, 마감이면 DeadlineExceeded (M-7)
            raise cancel.RequestCancelled(cancel.CANCELLED_MESSAGE) from e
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
