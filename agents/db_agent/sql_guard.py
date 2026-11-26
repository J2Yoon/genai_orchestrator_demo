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
from datetime import datetime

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
    kind: str = ""  # "" | "syntax" | "no_such_table" | "safety" | "needs_scope" | "cartesian"
    message: str = ""
    sql: str = ""  # 검증·LIMIT 적용 후 실행할 SQL
    raw_tables: tuple[str, ...] = ()  # 쓴 원시(raw) 테이블 (R2 — 부서 등급 확인용)
    raw_days: float = 0.0  # 기간으로 범위를 만족한 원시 조회의 기간(일). 요청 안에서 누적해 '나눠 조회'를 막는다 (B35)


# ---------------- 원시 테이블 범위 검사 (R2) ----------------
def _conjuncts(node: exp.Expression | None) -> list[exp.Expression]:
    """AND로 묶인 조건들. OR 아래의 조건은 범위로 인정하지 않는다(한쪽만 참이어도 통과하므로)."""
    if node is None:
        return []
    if isinstance(node, exp.Where):
        node = node.this
    if isinstance(node, exp.Paren):
        return _conjuncts(node.this)
    if isinstance(node, exp.And):
        return _conjuncts(node.left) + _conjuncts(node.right)
    return [node]


def _is_value(e: exp.Expression | None) -> bool:
    return isinstance(e, (exp.Literal, exp.Placeholder)) or (isinstance(e, exp.Neg) and isinstance(e.this, exp.Literal))


def _col(e: exp.Expression | None, aliases: set[str]) -> str | None:
    """이 표현이 범위를 검사하는 테이블의 컬럼이면 컬럼 이름(소문자). 다른 테이블 별칭이 붙은 컬럼은 제외."""
    if isinstance(e, exp.Column) and (not e.table or e.table.lower() in aliases):
        return e.name.lower()
    return None


def _parse_time(e: exp.Expression) -> datetime | None:
    if not isinstance(e, exp.Literal) or not e.is_string:
        return None
    s = e.this.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _scope_facts(conds: list[exp.Expression], aliases: set[str], time_col: str) -> tuple[set[str], datetime | None, datetime | None]:
    """(값으로 고정된 컬럼들, 기간 시작, 기간 끝)."""
    fixed: set[str] = set()
    lo = hi = None
    for c in conds:
        if isinstance(c, exp.EQ):
            for a, b in ((c.this, c.expression), (c.expression, c.this)):
                if (name := _col(a, aliases)) and _is_value(b):
                    fixed.add(name)
        elif isinstance(c, exp.In) and (name := _col(c.this, aliases)):
            vals = c.expressions
            if vals and all(_is_value(v) for v in vals) and not c.args.get("query"):
                fixed.add(name)
        elif isinstance(c, exp.Between) and _col(c.this, aliases) == time_col:
            lo, hi = _parse_time(c.args.get("low")) or lo, _parse_time(c.args.get("high")) or hi
        elif isinstance(c, (exp.GT, exp.GTE, exp.LT, exp.LTE)):
            left, right = c.this, c.expression
            if _col(left, aliases) == time_col:
                t, lower = _parse_time(right), isinstance(c, (exp.GT, exp.GTE))
            elif _col(right, aliases) == time_col:
                t, lower = _parse_time(left), isinstance(c, (exp.LT, exp.LTE))
            else:
                continue
            if t is not None:
                lo, hi = (t, hi) if lower else (lo, t)
    return fixed, lo, hi


# ---------------- 명백한 실수: 조인 조건 없는 조인 (R3) ----------------
def check_cartesian(root: exp.Expression) -> str | None:
    """조인 조건이 없어 행이 곱으로 불어나는 SELECT를 찾는다. 의도했을 리 없는 실수라 실행 전에 고치게 한다.
    조인된 테이블마다 ON/USING이 있거나, WHERE의 AND 조건에 그 테이블과 다른 테이블 컬럼을 잇는 등호가 있으면 정상."""
    for sel in root.find_all(exp.Select):
        joins = sel.args.get("joins") or []
        if not joins:
            continue
        frm = sel.args.get("from")
        first = frm.this if frm is not None else None
        sources = [first] + [j.this for j in joins]
        aliases = [s.alias_or_name.lower() if s is not None else "" for s in sources]
        links: set[frozenset] = set()
        for c in _conjuncts(sel.args.get("where")):
            if isinstance(c, exp.EQ) and isinstance(c.this, exp.Column) and isinstance(c.expression, exp.Column):
                a, b = c.this.table.lower(), c.expression.table.lower()
                if a and b and a != b:
                    links.add(frozenset((a, b)))
        for j, alias in zip(joins, aliases[1:]):
            on = j.args.get("on")
            # 파서가 조건 없는 JOIN을 'ON TRUE'로 채우기도 한다 → 상수 조건은 조건 없음으로 본다
            if (on is not None and not isinstance(on, (exp.Boolean, exp.Literal))) or j.args.get("using"):
                continue
            if isinstance(j.this, exp.Subquery) and not alias:
                continue
            if any(alias in pair for pair in links):
                continue
            return (  # 명시적 CROSS JOIN도 조건이 없으면 같은 위험이라 구분하지 않는다f"테이블 {alias or j.this.sql()}이(가) 조인 조건 없이 붙어 있어 행이 곱으로 불어난다(카티전 곱). "
                    "ON 조건(예: ON a.wafer_id = b.wafer_id)을 넣어 다시 작성하라.")
    return None


def check_scope(root: exp.Expression, raw_scopes: dict[str, dict]) -> tuple[str | None, tuple[str, ...], float]:
    """원시 테이블을 쓰는 SELECT마다 범위 조건(any_of 중 하나)이 있는지.
    반환: (부족하면 안내 문장, 쓴 원시 테이블들, 기간으로 만족한 경우 그 기간 일수 합 — 웨이퍼로 만족하면 0).
    확신이 없으면(OR, 서브쿼리 IN, 기간 한쪽만) 범위가 없는 것으로 본다 — 허용 쪽으로 넘어가지 않게."""
    scopes = {k.lower(): v for k, v in raw_scopes.items()}
    used: list[str] = []
    days = 0.0
    for sel in root.find_all(exp.Select):
        tables = [t for t in sel.find_all(exp.Table) if t.name.lower() in scopes and t.find_ancestor(exp.Select) is sel]
        if not tables:
            continue
        conds = _conjuncts(sel.args.get("where"))
        for j in sel.args.get("joins") or []:
            conds += _conjuncts(j.args.get("on"))
        for t in tables:
            name = t.name.lower()
            used.append(t.name)
            rule = scopes[name]
            time_col = str(rule.get("time_column", "")).lower()
            max_days = float(rule.get("max_days", 3))
            fixed, lo, hi = _scope_facts(conds, {t.alias_or_name.lower(), name}, time_col)
            matched = None
            for option in rule.get("any_of", []):
                cols = [str(c).lower() for c in option]
                if all(c in fixed for c in cols if c != time_col) and (
                        time_col not in cols or (lo and hi and hi > lo and (hi - lo).total_seconds() <= max_days * 86400)):
                    matched = cols
                    if time_col not in cols:
                        break  # 웨이퍼 등 기간 없는 범위가 가장 좁다 — 기간 누적에 넣지 않음
            if matched is None:
                span = f" (지금 기간 조건: {lo or '없음'} ~ {hi or '없음'})" if time_col else ""
                return (f"원시 테이블 {t.name}은 범위를 좁혀야 조회할 수 있다{span}. {rule.get('hint', '')} "
                        f"전체를 훑는 대신 요약 테이블로 먼저 대상을 좁혀라.", tuple(used), days)
            if time_col in matched:
                days += (hi - lo).total_seconds() / 86400
    return None, tuple(dict.fromkeys(used)), days


def _fail(kind: str, msg: str) -> GuardResult:
    return GuardResult(False, kind, msg)


def check_sql(sql: str, allowed_tables: set[str], sensitive_columns: set[str], max_rows: int,
              known_tables: set[str] | None = None, raw_scopes: dict[str, dict] | None = None) -> GuardResult:
    """known_tables: DB에 실제로 있는 테이블(없으면 allowed_tables로 간주).
    허용 안 된 '실제' 테이블·시스템 테이블 → safety(거부), 존재하지 않는 이름(오타) → no_such_table(수정 가능).
    raw_scopes: 원시 테이블 → 범위 규칙. 범위가 없으면 needs_scope(거부가 아니라 좁혀서 다시) — R2."""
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

    if (msg := check_cartesian(root)) is not None:
        return _fail("cartesian", msg)

    raw_used: tuple[str, ...] = ()
    raw_days = 0.0
    if raw_scopes:
        msg, raw_used, raw_days = check_scope(root, raw_scopes)
        if msg:
            return GuardResult(False, "needs_scope", msg, raw_tables=raw_used)

    return GuardResult(True, sql=_apply_limit(root, max_rows + 1), raw_tables=raw_used, raw_days=raw_days)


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
