"""DB agent의 판단 근거 (U0) — 실제로 실행한 SQL과 질문 구조화 결과에서 코드가 만든다. LLM 없음.

- 데이터: 실행한 SQL이 읽은 테이블을 스키마 설명(한글)으로 + 행 수
- 조건: 실행한 SQL의 WHERE(AND)에서 '컬럼 = 값', 'IN (값들)', 기간(>=, <, BETWEEN) — 컬럼도 한글 설명으로
- 해석: 질문 구조화가 정한 조회 대상(metric)
- 가정: 구조화가 적용한 기본값
SQL 원문·내부 테이블 이름은 보이지 않는다 (가독성·내부 구조 비노출).
"""
import re

import sqlglot
from sqlglot import exp

from agents.db_agent.knowledge import Knowledge
from contracts.schemas import TraceNote

_SHORT = re.compile(r"[:(.'\"]")


def _short(desc: str, limit: int = 24) -> str:
    """'웨이퍼별 수율 (EDS 기준): ...' → '웨이퍼별 수율'."""
    head = _SHORT.split(desc or "", 1)[0].strip()
    return head[:limit] or desc[:limit]


def _col_label(k: Knowledge, tables: list[str], col: str) -> str:
    for t in tables:
        info = k.column(t, col)
        if info and info.desc:
            return _short(info.desc, 16)
    return col


def _value_of(e: exp.Expression, params: dict) -> str | None:
    if isinstance(e, exp.Literal):
        return e.this
    if isinstance(e, exp.Neg) and isinstance(e.this, exp.Literal):
        return "-" + e.this.this
    if isinstance(e, exp.Placeholder) and e.name in params:  # 정형 쿼리의 :매개변수 → 실제 값
        return str(params[e.name])
    return None


def _conjuncts(node):
    if node is None:
        return []
    if isinstance(node, exp.Where):
        node = node.this
    if isinstance(node, exp.Paren):
        return _conjuncts(node.this)
    if isinstance(node, exp.And):
        return _conjuncts(node.left) + _conjuncts(node.right)
    return [node]


_INTERNAL = re.compile(r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b|\b(CASE|WHEN|SELECT|JOIN|GROUP BY|MAX|MIN|피벗|서브쿼리|조건부 집계)\b")


def user_facing(assumption: str) -> bool:
    """사용자가 읽고 바로잡을 수 있는 가정인가. 구현 메모(컬럼 이름·SQL 방법)는 아니다.
    예: '제품 미지정 → 전 제품 포함'(O) / '피벗은 step_id별 MAX/MIN 조건부 집계로 구현'(X)"""
    return not _INTERNAL.search(assumption or "")


def sql_facts(sql: str, params: dict | None = None) -> dict:
    """{tables: [...], equals: {col: [값...]}, ranges: {col: [하한, 상한, 상한 미포함?]}} — 실행한 SQL(+매개변수 값)에서만."""
    params = dict(params or {})

    def _value(e):  # noqa: F811 - 이 SQL의 매개변수 값으로 묶은 값 해석
        return _value_of(e, params)

    out: dict = {"tables": [], "equals": {}, "ranges": {}}
    try:
        root = sqlglot.parse_one(sql, read="sqlite")
    except Exception:  # noqa: BLE001 - 근거를 못 뽑아도 응답은 나간다
        return out
    ctes = {c.alias_or_name.lower() for c in root.find_all(exp.CTE)}
    out["tables"] = list(dict.fromkeys(t.name for t in root.find_all(exp.Table) if t.name and t.name.lower() not in ctes))
    for sel in root.find_all(exp.Select):
        for c in _conjuncts(sel.args.get("where")):
            if isinstance(c, exp.EQ) and isinstance(c.this, exp.Column) and (v := _value(c.expression)) is not None:
                out["equals"].setdefault(c.this.name, [])
                if v not in out["equals"][c.this.name]:
                    out["equals"][c.this.name].append(v)
            elif isinstance(c, exp.In) and isinstance(c.this, exp.Column) and not c.args.get("query"):
                vals = [v for v in (_value(x) for x in c.expressions) if v is not None]
                if vals:
                    out["equals"].setdefault(c.this.name, []).extend(v for v in vals if v not in out["equals"].get(c.this.name, []))
            elif isinstance(c, exp.Between) and isinstance(c.this, exp.Column):
                lo, hi = _value(c.args.get("low")), _value(c.args.get("high"))
                r = out["ranges"].setdefault(c.this.name, [None, None, False])
                r[0], r[1], r[2] = lo or r[0], hi or r[1], False
            elif isinstance(c, (exp.GT, exp.GTE, exp.LT, exp.LTE)):
                if isinstance(c.this, exp.Column) and (v := _value(c.expression)) is not None:
                    col, lower, strict = c.this.name, isinstance(c, (exp.GT, exp.GTE)), isinstance(c, (exp.GT, exp.LT))
                elif isinstance(c.expression, exp.Column) and (v := _value(c.this)) is not None:
                    col, lower, strict = c.expression.name, isinstance(c, (exp.LT, exp.LTE)), isinstance(c, (exp.GT, exp.LT))
                else:
                    continue
                r = out["ranges"].setdefault(col, [None, None, False])
                if lower:
                    r[0] = v
                else:
                    r[1], r[2] = v, strict
    return out


def freshness_text(k: Knowledge, tables: list[str], db_path=None) -> str:
    """읽은 테이블의 데이터 반영 시각 — '수율 11-25 19:15까지 · 공정 이력 11-24 11:43까지' (T1).
    시각 컬럼이 없는 테이블은 기준 테이블로 합친다(같은 기준이면 한 번만)."""
    if db_path is None:
        from contracts.config import get_settings
        db_path = get_settings().fab_db_path
    parts: dict[str, str] = {}
    for t in tables:
        src = k.freshness_source(t)
        latest = k.latest(db_path, t) if src else None
        if latest and src[0] not in parts:
            parts[src[0]] = f"{_short(k.table_desc(src[0]), 10)} {latest[5:]}까지"
    return " · ".join(parts.values())


def build_notes(k: Knowledge, sql: str, rows: int, structured=None, params: dict | None = None,
                db_path=None) -> list[TraceNote]:
    f = sql_facts(sql, params)
    tables = [t for t in f["tables"] if t in k.schema.get("tables", {})]
    notes: list[TraceNote] = []
    if structured is not None and getattr(structured, "metric", ""):
        notes.append(TraceNote(kind="해석", text=f"조회 대상: {structured.metric}"))
    if tables:
        labels = " + ".join(_short(k.table_desc(t)) for t in tables)
        notes.append(TraceNote(kind="데이터", text=f"본 데이터: {labels} · 결과 {rows:,}행"))
        fresh = freshness_text(k, tables, db_path)
        if fresh:
            notes.append(TraceNote(kind="시점", text=f"데이터 반영: {fresh}"))
    conds = []
    for col, vals in f["equals"].items():
        shown = ", ".join(vals[:5]) + (f" 외 {len(vals) - 5}개" if len(vals) > 5 else "")
        conds.append(f"{_col_label(k, tables, col)} = {shown}")
    for col, (lo, hi, hi_excl) in f["ranges"].items():
        span = f"{lo or '처음'} ~ {hi or '끝'}" + (" 전까지" if hi and hi_excl else "")
        conds.append(f"{_col_label(k, tables, col)}: {span}")
    if conds:
        notes.append(TraceNote(kind="조건", text="조건: " + " / ".join(conds)))
    for a in [a for a in (getattr(structured, "assumptions", None) or []) if user_facing(a)][:3]:
        notes.append(TraceNote(kind="가정", text=a))
    for n in notes:
        n.agent = "db"
    return notes
