"""질의응답 기록 + 답변 평가 DB (T3, docs/qa_store_plan.md).

- 접속 주소 `QA_DB_URL` 하나로 DB 종류를 정한다. 없으면 데모용 SQLite `shared/qa.sqlite`.
  회사: `mysql+pymysql://user@host/db?charset=utf8mb4` (+ pymysql 설치) — 코드 변경 없음.
- 표: qa_turn(턴 하나 = 한 행), qa_feedback(답 하나에 평가 하나, 다시 누르면 덮어쓰기)
- 이 DB에 접근하는 곳은 이 모듈뿐이다 (진행·결과·취소와 같은 원칙).
- SQLite와 MySQL 차이(덮어쓰기 문법, 긴 글, 문자셋, 키 길이)는 여기서 맞춘다. 시각은 UTC.
"""
import os
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import (JSON, Column, DateTime, Float, Integer, MetaData, String, Table, Text, create_engine, event,
                        select, update)
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.engine import Engine

from contracts.config import get_settings

LongText = Text().with_variant(MEDIUMTEXT(), "mysql")  # MySQL TEXT는 64KB → 답 원문은 MEDIUMTEXT
MYSQL_OPTS = {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"}  # 한글·이모지

metadata = MetaData()

qa_turn = Table(
    "qa_turn", metadata,
    Column("trace_id", String(80), primary_key=True),
    Column("session_id", String(64), index=True),
    Column("user_id", String(64), index=True),
    Column("dept", String(64)),
    Column("question", LongText),
    Column("answer", LongText),
    Column("status", String(24), index=True),  # running / ok / error / recursion_limit / cancelled / lost
    Column("route", JSON),
    Column("steps", JSON),
    Column("limits", JSON),
    Column("freshness", JSON),
    Column("llm_calls", Integer),
    Column("input_tokens", Integer),
    Column("output_tokens", Integer),
    Column("created_at", DateTime, index=True),
    Column("finished_at", DateTime),
    Column("elapsed_s", Float),
    **MYSQL_OPTS,
)

qa_feedback = Table(
    "qa_feedback", metadata,
    Column("trace_id", String(80), primary_key=True),
    Column("user_id", String(64), index=True),
    Column("rating", String(8), index=True),
    Column("reasons", JSON),
    Column("comment", Text),
    Column("created_at", DateTime),
    Column("updated_at", DateTime, index=True),
    **MYSQL_OPTS,
)

_engines: dict[str, Engine] = {}
_lock = threading.Lock()


def db_url() -> str:
    url = os.environ.get("QA_DB_URL")
    if url:
        return url
    path = get_settings().shared_dir / "qa.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{path.as_posix()}"


def engine() -> Engine:
    """주소별로 하나. 처음 연결 때 표를 만든다(있으면 그대로)."""
    url = db_url()
    with _lock:
        eng = _engines.get(url)
        if eng is None:
            kw = {"pool_pre_ping": True}
            if url.startswith("sqlite"):
                kw["connect_args"] = {"check_same_thread": False, "timeout": 30}
            eng = create_engine(url, **kw)
            if url.startswith("sqlite"):
                @event.listens_for(eng, "connect")
                def _wal(dbapi_con, _rec):  # 작업 스레드 여러 개가 동시에 써도 안전하게
                    dbapi_con.execute("PRAGMA journal_mode=WAL")
                    dbapi_con.execute("PRAGMA busy_timeout=30000")
            metadata.create_all(eng)
            _engines[url] = eng
        return eng


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)  # UTC 기준 naive (DB 종류와 무관하게 같게)


def _upsert(table: Table, row: dict, key: str, update_cols: list[str]):
    """덮어쓰기 — DB 종류별 문법 차이를 여기서만."""
    eng = engine()
    name = eng.dialect.name
    if name == "mysql":
        from sqlalchemy.dialects.mysql import insert
        stmt = insert(table).values(**row)
        stmt = stmt.on_duplicate_key_update(**{c: stmt.inserted[c] for c in update_cols})
    elif name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
        stmt = insert(table).values(**row)
        stmt = stmt.on_conflict_do_update(index_elements=[key], set_={c: stmt.excluded[c] for c in update_cols})
    else:  # PostgreSQL 등
        from sqlalchemy.dialects.postgresql import insert
        stmt = insert(table).values(**row)
        stmt = stmt.on_conflict_do_update(index_elements=[key], set_={c: stmt.excluded[c] for c in update_cols})
    with eng.begin() as con:
        con.execute(stmt)


# ---------------- 질의응답 턴 ----------------
def start_turn(trace_id: str, session_id: str, user_id: str | None, dept: str | None, question: str) -> None:
    _upsert(qa_turn, {"trace_id": trace_id, "session_id": session_id, "user_id": user_id, "dept": dept,
                      "question": question, "status": "running", "created_at": _now()},
            "trace_id", ["session_id", "user_id", "dept", "question", "status", "created_at"])


def finish_turn(trace_id: str, *, answer: str, status: str, route: list | None = None, steps: list | None = None,
                limits: list | None = None, freshness: dict | None = None, llm_calls: int = 0,
                input_tokens: int = 0, output_tokens: int = 0, elapsed_s: float | None = None) -> None:
    with engine().begin() as con:
        con.execute(update(qa_turn).where(qa_turn.c.trace_id == trace_id).values(
            answer=answer, status=status, route=route or [], steps=steps or [], limits=limits or [], freshness=freshness,
            llm_calls=llm_calls, input_tokens=input_tokens, output_tokens=output_tokens,
            finished_at=_now(), elapsed_s=elapsed_s))


def mark_running_lost() -> int:
    """Main 기동 시: 이전 프로세스가 처리하던 턴은 사라졌다."""
    with engine().begin() as con:
        return con.execute(update(qa_turn).where(qa_turn.c.status == "running")
                           .values(status="lost", finished_at=_now())).rowcount


def turn(trace_id: str) -> dict | None:
    with engine().connect() as con:
        r = con.execute(select(qa_turn).where(qa_turn.c.trace_id == trace_id)).mappings().first()
    return dict(r) if r else None


def recent_turns(session_id: str, limit: int = 6, *, exclude: str | None = None) -> list[dict]:
    """그 세션에서 답이 있는 최근 턴 (오래된 것부터). 취소·오류·처리 중·사라진 턴은 뺀다 — 실험(MAIN_MEMORY=qa)용."""
    q = (select(qa_turn.c.trace_id, qa_turn.c.question, qa_turn.c.answer, qa_turn.c.created_at)
         .where(qa_turn.c.session_id == session_id, qa_turn.c.status == "ok")
         .order_by(qa_turn.c.created_at.desc()).limit(limit + 1))
    with engine().connect() as con:
        rows = [dict(r) for r in con.execute(q).mappings()]
    rows = [r for r in rows if r["trace_id"] != exclude][:limit]
    return list(reversed(rows))


def session_context(trace_id: str, limit: int = 3) -> list[dict]:
    """그 턴과 같은 대화에서 **앞서** 성공한 턴 (오래된 것부터, 최대 limit개) — 후속 질문을 평가 문항으로 재현할 때의 맥락
    (docs/feedback_to_eval_plan.md)."""
    t = turn(trace_id)
    if not t or not t.get("session_id") or t.get("created_at") is None:
        return []
    q = (select(qa_turn.c.trace_id, qa_turn.c.question, qa_turn.c.route, qa_turn.c.created_at)
         .where(qa_turn.c.session_id == t["session_id"], qa_turn.c.status == "ok", qa_turn.c.created_at < t["created_at"])
         .order_by(qa_turn.c.created_at.desc()).limit(limit))
    with engine().connect() as con:
        return list(reversed([dict(r) for r in con.execute(q).mappings()]))


# ---------------- 답변 평가 ----------------
def set_feedback(trace_id: str, user_id: str, rating: str, reasons: list, comment: str) -> None:
    now = _now()
    _upsert(qa_feedback, {"trace_id": trace_id, "user_id": user_id, "rating": rating, "reasons": reasons,
                          "comment": comment, "created_at": now, "updated_at": now},
            "trace_id", ["user_id", "rating", "reasons", "comment", "updated_at"])  # created_at은 처음 값 유지


def get_feedback(trace_id: str) -> dict | None:
    with engine().connect() as con:
        r = con.execute(select(qa_feedback).where(qa_feedback.c.trace_id == trace_id)).mappings().first()
    return dict(r) if r else None


def feedback_rows(since_days: int = 7) -> list[dict]:
    """평가 + 그 턴의 질문·답·경로 (모아 보기용). since_days=0이면 전체."""
    q = (select(qa_feedback, qa_turn.c.question, qa_turn.c.answer, qa_turn.c.route, qa_turn.c.dept)
         .select_from(qa_feedback.outerjoin(qa_turn, qa_feedback.c.trace_id == qa_turn.c.trace_id))
         .order_by(qa_feedback.c.updated_at.desc()))
    if since_days:
        q = q.where(qa_feedback.c.updated_at >= _now() - timedelta(days=since_days))
    with engine().connect() as con:
        return [dict(r) for r in con.execute(q).mappings()]


def reset_engines() -> None:
    """테스트용 — 주소(SHARED_DIR·QA_DB_URL)가 바뀌면 새로 연결."""
    with _lock:
        for e in _engines.values():
            e.dispose()
        _engines.clear()
