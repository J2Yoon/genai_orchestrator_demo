"""④ 정적 검증 — 코드로 강제하는 안전장치 (plan.md 3.4, 원본 migration-plan 4장 'SQL 안전성').

- 문자열 검색이 아니라 SQL 파서(sqlglot)로 판단
- 정확히 1문, SELECT(WITH/UNION 포함)만
- 쓰기·DDL·PRAGMA·ATTACH·트랜잭션 노드 금지
- 참조 테이블 ⊆ 허용 목록 (CTE 이름 제외), 시스템 테이블 금지
- 위험 함수(load_extension 등) 금지, 민감 컬럼 금지
- LIMIT 강제: 없으면 max_rows+1 주입, 크면 줄임 (+1은 '초과' 판정용)
"""
import logging
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

logging.getLogger("sqlglot").setLevel(logging.ERROR)

_FORBIDDEN_NODE_NAMES = (
    "Insert", "Update", "Delete", "Drop", "Create", "Alter", "AlterTable", "Merge", "Command",
    "Pragma", "Attach", "Detach", "Transaction", "Commit", "Rollback", "Set", "Use", "TruncateTable",
    "Into",  # SELECT ... INTO
)
_FORBIDDEN_NODES = tuple(t for t in (getattr(exp, n, None) for n in _FORBIDDEN_NODE_NAMES) if t is not None)
_FORBIDDEN_FUNCS = {"load_extension", "readfile", "writefile", "fts3_tokenizer", "edit", "zipfile", "sqlite_offset"}
_SET_OPS = tuple(t for t in (getattr(exp, n, None) for n in ("SetOperation", "Union", "Intersect", "Except")) if t)


_WRITE_WORDS = {
    "INSERT", "UPDATE", "DELETE", "DROP", "CREATE", "ALTER", "REPLACE", "VACUUM", "ATTACH", "DETACH", "PRAGMA",
    "BEGIN", "COMMIT", "ROLLBACK", "END", "REINDEX", "ANALYZE", "SAVEPOINT", "RELEASE", "TRUNCATE", "GRANT",
    "REVOKE", "MERGE", "UPSERT", "LOAD", "COPY",
}


def _first_word(sql: str) -> str:
    s = sql.lstrip()
    while s.startswith(("--", "/*")):  # 앞쪽 주석 건너뛰기
        s = s.split("\n", 1)[1].lstrip() if s.startswith("--") else s.split("*/", 1)[-1].lstrip()
    return (s.split(None, 1) or [""])[0].upper().strip("(;")


@dataclass
class GuardResult:
    ok: bool
    kind: str = ""  # "" | "syntax" | "no_such_table" | "safety"
    message: str = ""
    sql: str = ""  # 검증·LIMIT 적용 후 실행할 SQL


def _fail(kind: str, msg: str) -> GuardResult:
    return GuardResult(False, kind, msg)


def check_sql(sql: str, allowed_tables: set[str], sensitive_columns: set[str], max_rows: int,
              known_tables: set[str] | None = None) -> GuardResult:
    """known_tables: DB에 실제로 있는 테이블(없으면 allowed_tables로 간주).
    허용 안 된 '실제' 테이블·시스템 테이블 → safety(거부), 존재하지 않는 이름(오타) → no_such_table(수정 가능)."""
    sql = (sql or "").strip()
    if not sql:
        return _fail("syntax", "빈 SQL입니다.")
    write_word = _first_word(sql) in _WRITE_WORDS
    try:
        statements = [s for s in sqlglot.parse(sql, read="sqlite") if s is not None]
    except ParseError as e:
        if write_word:
            return _fail("safety", f"SELECT 조회만 허용됩니다 ({_first_word(sql)}).")
        return _fail("syntax", f"SQL 구문 오류: {str(e).splitlines()[0]}")
    if len(statements) != 1:
        return _fail("safety", f"SQL은 정확히 1문이어야 합니다 (현재 {len(statements)}문).")
    root = statements[0]

    if not isinstance(root, (exp.Select, *_SET_OPS)):
        if write_word or isinstance(root, _FORBIDDEN_NODES):
            return _fail("safety", f"SELECT 조회만 허용됩니다 (현재: {_first_word(sql) or type(root).__name__}).")
        return _fail("syntax", f"SELECT 문으로 해석할 수 없습니다. 구문을 확인하라 (시작: '{sql[:30]}').")
    for node in root.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            return _fail("safety", f"허용되지 않는 구문이 포함돼 있습니다: {type(node).__name__}")

    cte_names = {c.alias_or_name.lower() for c in root.find_all(exp.CTE)}
    allowed_lower = {t.lower() for t in allowed_tables}
    known_lower = {t.lower() for t in (known_tables or allowed_tables)}
    for t in root.find_all(exp.Table):
        name = t.name.lower()
        if not name or name in cte_names:
            continue
        if t.args.get("db") or t.args.get("catalog"):
            return _fail("safety", f"다른 데이터베이스 참조는 허용되지 않습니다: {t.sql()}")
        if name.startswith("sqlite_") or (name in known_lower and name not in allowed_lower):
            return _fail("safety", f"허용되지 않은 테이블입니다: {t.name}")
        if name not in allowed_lower:
            return _fail("no_such_table", f"없는 테이블입니다: {t.name}")

    for f in root.find_all(exp.Anonymous):
        if str(f.name).lower() in _FORBIDDEN_FUNCS:
            return _fail("safety", f"허용되지 않는 함수입니다: {f.name}")

    # OFFSET 페이지 나누기 금지: 결과 전체가 자동으로 전달되는데, 페이지를 넘기면 '마지막 성공 쿼리 = 답' 규칙 때문에
    # 마지막 페이지만 답이 된다 (2026-11-25 codegen 연동 중 발견: 설비 15행 중 5행만 반환)
    if isinstance(root, exp.Select) and root.args.get("offset") is not None:
        return _fail("syntax", "OFFSET으로 나눠 조회하지 말 것. 결과는 행 수와 상관없이 전체가 자동으로 전달된다. "
                               "OFFSET을 빼고 한 번에 조회하라.")

    sens = {c.lower() for c in sensitive_columns}
    if sens:
        for c in root.find_all(exp.Column):
            if c.name.lower() in sens:
                return _fail("safety", f"민감 컬럼은 조회할 수 없습니다: {c.name}")

    return GuardResult(True, sql=_apply_limit(root, max_rows + 1))


def _apply_limit(root: exp.Expression, cap: int) -> str:
    if isinstance(root, exp.Select):
        lim = root.args.get("limit")
        if lim is None:
            root = root.limit(cap)
        else:
            val = lim.expression if hasattr(lim, "expression") else None
            try:
                n = int(val.name) if val is not None else None
            except (TypeError, ValueError):
                n = None
            if n is None or n > cap:
                root = root.limit(cap)
        return root.sql(dialect="sqlite")
    # UNION 등: 감싸서 제한
    return f"SELECT * FROM ({root.sql(dialect='sqlite')}) AS _q LIMIT {cap}"
