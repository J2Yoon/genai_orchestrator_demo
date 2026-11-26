"""DB agent 툴 5종 (plan.md 3.3).

- 모든 툴은 실패를 예외가 아니라 LLM이 읽을 문자열로 돌려준다.
- 안전장치·상한·시간 예산은 툴 안의 코드가 강제한다(프롬프트에 의존하지 않음).
- SQL 원문과 탐색한 값은 응답이 아니라 로그로만 나간다 (LLM 컨텍스트에는 들어감).
- 진행 상태(화면 표시)는 도구 hook 미들웨어가 도구 실행 전후에 자동으로 기록한다 (contracts/progress.py).
"""
import re

from langchain.tools import tool

from agents.db_agent import state as st
from agents.db_agent.executor import ExecResult, connect_ro, estimate, run_query
from agents.db_agent.knowledge import get_knowledge
from agents.db_agent.settings import get_db_settings, row_cap
from agents.db_agent.sql_guard import check_sql
from contracts import progress
from contracts.config import get_settings
from contracts.context import get_depth, get_user
from contracts.log_utils import log_event
from contracts.tool_hooks import dept_allowed_tiers, note_denial

SAMPLE_ROWS_FOR_LLM = 10
_PARAM = re.compile(r":(\w+)")

_NEXT_ACTION = {
    "syntax": "SQL 문법을 고쳐 다시 run_sql 하라.",
    "no_such_column": "describe_table로 실제 컬럼명을 확인한 뒤 다시 작성하라.",
    "no_such_table": "list_tables로 실제 테이블명을 확인한 뒤 다시 작성하라.",
    "timeout": "기간·대상 범위를 좁히거나 집계해서 다시 작성하라.",
    "too_many": "결과가 너무 많다. 기간·대상을 좁히거나 GROUP BY로 집계하라.",
    "cartesian": "조인 조건(ON)을 넣어 SQL을 고쳐라. 행이 곱으로 불어나는 조회는 의도한 결과가 아니다.",
    "db_error": "오류 메시지를 읽고 SQL을 고쳐라.",
    "needs_scope": ("지시문에 대상(웨이퍼 ID, 설비)과 짧은 기간이 있으면 그 조건을 WHERE에 넣어 다시 작성하라. "
                    "요약 테이블(fdc_summary 등)로 먼저 대상 웨이퍼를 좁혀도 된다. 지시문에 범위가 없으면 추측하지 말고 "
                    "최종 답을 '[정보 부족] 원시 센서 데이터는 범위가 필요합니다: 웨이퍼 ID 또는 설비와 3일 이내 기간'으로 끝내라."),
}



# ---------------- 공통 가드 ----------------
def _gate() -> str | None:
    s = st.current()
    if s.stopped:
        return f"[중단] {s.stopped} 더 이상 툴을 호출하지 말고 지금까지의 결과로 종료하라."
    if s.elapsed() > get_db_settings().request_budget:
        s.stopped = f"요청 시간 예산({get_db_settings().request_budget}s)을 넘었습니다."
        return f"[중단] {s.stopped} 더 이상 툴을 호출하지 말고 종료하라."
    return None


def _history() -> str:
    tried = [a for a in st.current().attempts if a.sql]
    if not tried:
        return ""
    lines = [f"  #{i + 1} [{a.kind}] {a.sql.strip()[:400]}  → {a.message[:200]}" for i, a in enumerate(tried)]
    return "\n이전 시도:\n" + "\n".join(lines)


def _sample(df) -> str:
    return "```csv\n" + df.head(SAMPLE_ROWS_FOR_LLM).to_csv(index=False) + "```"


def _execute(tool_name: str, sql: str, params: dict | None = None) -> str:
    """run_sql / run_template 공통: 검증 → 실행 → 점검 → 상태 기록 → LLM용 문자열."""
    s = st.current()
    cfg = get_db_settings()
    k = get_knowledge()
    log_event("db", "tool", trace_id=s.trace_id, tool=tool_name, sql=sql, params=params)

    cap = row_cap(cfg, get_depth())  # 요청자별 상한: 사람이 직접 / agent가 요청 (R3)
    g = check_sql(sql, k.allowed_tables(), k.sensitive_columns(), cap, known_tables=set(k.tables()),
                  raw_scopes=k.raw_scopes())
    if not g.ok:
        s.attempts.append(st.Attempt(tool_name, sql, g.kind, g.message, 0))
        if g.kind == "safety":
            s.safety_violation = g.message
            s.stopped = "안전 규칙 위반으로 요청을 거부합니다."
            return f"[거부] {g.message} 이 요청은 처리할 수 없다. SQL을 고치지 말고 바로 종료하라."
        return _failure(tool_name, g.kind, g.message)
    max_days = max((float(r.get("max_days", 3)) for r in k.raw_scopes().values()), default=3.0)
    if g.raw_days and s.raw_days + g.raw_days > max_days + 1e-9:  # 기간을 나눠 여러 번 조회해 상한을 피하는 것 방지 (B35)
        msg = (f"이 요청에서 원시 데이터를 이미 {s.raw_days:g}일 조회했다. 기간을 나눠 여러 번 조회해도 합계 {max_days:g}일을 넘을 수 없다 "
               f"(이번 {g.raw_days:g}일). 마지막 조회만 답이 되므로 나눠 조회하면 결과도 틀린다.")
        s.attempts.append(st.Attempt(tool_name, sql, "needs_scope", msg, 0))
        return _failure(tool_name, "needs_scope", msg)
    if g.raw_tables and "raw" not in dept_allowed_tiers(get_user()):  # 부서 등급 (R2)
        reason = f"이 부서는 원시 데이터({', '.join(g.raw_tables)})를 조회할 수 없습니다. 요약 데이터만 가능합니다."
        note_denial("db", tool_name, "tier:raw", reason, {"tables": list(g.raw_tables)})
        s.attempts.append(st.Attempt(tool_name, sql, "not_allowed", reason, 0))
        s.safety_violation, s.stopped = reason, "원시 데이터 권한이 없습니다."
        return f"[거부] {reason} 요약 테이블로 답할 수 있으면 그렇게 하고, 아니면 바로 종료하라."

    est = estimate(get_settings().fab_db_path, g.sql, params)  # 실행 전 크기 추정 — 막지 않고 알리고 기록 (R3)
    if est.full_scans:
        log_event("db", "estimate", trace_id=s.trace_id, full_scans=est.full_scans, scan_rows=est.scan_rows)
    if est.scan_rows >= cfg.big_scan_rows:
        progress.emit("info", "big_scan", "큰 조회 실행 중 — 시간이 걸릴 수 있습니다",
                      f"약 {est.scan_rows:,}행 탐색 ({', '.join(est.full_scans)})")
    r: ExecResult = run_query(get_settings().fab_db_path, g.sql, params, cfg.query_timeout, cap)
    s.attempts.append(st.Attempt(tool_name, g.sql, r.kind or "ok", r.message, r.elapsed_ms, len(r.df)))
    if r.ok:
        s.raw_days += g.raw_days
    if not r.ok:
        if r.kind == "safety":
            s.safety_violation = r.message
            s.stopped = "안전 규칙 위반으로 요청을 거부합니다."
            return f"[거부] {r.message} SQL을 고치지 말고 바로 종료하라."
        return _failure(tool_name, r.kind, r.message)

    s.last_ok_sql, s.last_ok_df, s.last_ok_source, s.last_ok_params = g.sql, r.df, tool_name, params
    if r.kind == "empty":
        if cfg.feature_empty_recheck and not s.empty_rechecked:
            s.empty_rechecked = True
            return ("결과 0건. 조건에 쓴 문자열·코드값이 실제로 있는지 probe_values로 확인한 뒤 "
                    "값이 틀렸으면 고쳐서 한 번 더 실행하라. 값이 맞다면 0건이 답이다.")
        return "결과 0건 (조건값 확인 완료). 0건이 답이다."
    cols = ", ".join(map(str, r.df.columns))
    more = (f" (여기에는 앞 {SAMPLE_ROWS_FOR_LLM}행만 보이지만 **{len(r.df)}행 전체가 자동으로 전달된다** — "
            "나머지를 보려고 LIMIT/OFFSET으로 나눠 다시 조회하지 말 것. 마지막 성공 쿼리가 답이 된다)") \
        if len(r.df) > SAMPLE_ROWS_FOR_LLM else ""
    return f"성공: {len(r.df)}행, 컬럼: {cols}{more}\n{_sample(r.df)}"


def _failure(tool_name: str, kind: str, message: str) -> str:
    s = st.current()
    s.sql_failures += 1
    if s.sql_failures > get_db_settings().max_retries:
        s.stopped = f"SQL 실패가 {s.sql_failures}회로 재시도 상한({get_db_settings().max_retries})을 넘었습니다."
        return f"[중단] {s.stopped} 마지막 오류: {message}{_history()}\n더 이상 시도하지 말고 종료하라."
    left = get_db_settings().max_retries - s.sql_failures + 1
    return f"[실패:{kind}] {message}\n다음 행동: {_NEXT_ACTION.get(kind, _NEXT_ACTION['db_error'])} (남은 시도 {left}회){_history()}"


# ---------------- 툴 구현 (테스트는 이 함수를 직접 호출) ----------------
def list_tables_impl() -> str:
    if (stop := _gate()) is not None:
        return stop
    k = get_knowledge()
    return "\n".join(f"- {t}: {k.table_desc(t)}" for t in k.tables() if t in k.allowed_tables())


def describe_table_impl(table: str) -> str:
    if (stop := _gate()) is not None:
        return stop
    k = get_knowledge()
    if table not in k.allowed_tables():
        return f"[실패] 허용되지 않았거나 없는 테이블: {table}. list_tables로 확인하라."
    con = connect_ro(get_settings().fab_db_path)
    try:
        pragma = {r[1]: r[2] for r in con.execute(f'PRAGMA table_info("{table}")')}
    finally:
        con.close()
    lines = [f"{table}: {k.table_desc(table)}", "컬럼 (이름 | 타입 | probe | 설명):"]
    for c in k.columns(table):
        if c.sensitive:
            continue
        lines.append(f"  {c.name} | {pragma.get(c.name, '?')} | {c.probe} | {c.desc}")
    joins = [j for j in k.schema.get("joins", []) if table in j]
    if joins:
        lines.append("조인: " + " / ".join(joins))
    return "\n".join(lines)


def probe_values_impl(table: str, column: str, search: str | None = None, limit: int = 20) -> str:
    if (stop := _gate()) is not None:
        return stop
    s = st.current()
    cfg = get_db_settings()
    if s.probe_count >= cfg.probe_limit:
        return f"[상한] probe 호출 상한({cfg.probe_limit}회)에 도달했다. 지금까지 확인한 값으로 진행하라."
    k = get_knowledge()
    if table not in k.allowed_tables():
        return f"[실패] 허용되지 않았거나 없는 테이블: {table}"
    info = k.column(table, column)
    if info is None:
        return f"[실패] {table}에 {column} 컬럼이 없다. describe_table로 확인하라."
    if info.sensitive or info.probe == "false":
        return f"[거부] {table}.{column}은 값 확인이 허용되지 않는 컬럼이다."
    if info.probe == "search" and not search:
        return f"[실패] {table}.{column}은 값이 많아 search(부분 문자열)가 필요하다. 예: search='LT1116'"
    s.probe_count += 1
    limit = max(1, min(int(limit or 20), 50))
    col, tbl = f'"{column}"', f'"{table}"'
    con = connect_ro(get_settings().fab_db_path)
    try:
        if info.kind == "datetime" and not search:
            lo, hi, n = con.execute(f"SELECT MIN({col}), MAX({col}), COUNT(*) FROM {tbl}").fetchone()
            out = f"{table}.{column} 범위: {lo} ~ {hi} (행 {n}개)"
        else:
            where, params = "", []
            if search:
                where, params = f"WHERE {col} LIKE ?", [f"%{search}%"]
            total = con.execute(f"SELECT COUNT(DISTINCT {col}) FROM {tbl} {where}", params).fetchone()[0]
            rows = con.execute(
                f"SELECT {col}, COUNT(*) FROM {tbl} {where} GROUP BY {col} ORDER BY COUNT(*) DESC, {col} LIMIT ?",
                [*params, limit],
            ).fetchall()
            if not rows:
                out = f"{table}.{column}에 '{search}'를 포함하는 값이 없다." if search else f"{table}.{column} 값 없음"
            else:
                vals = ", ".join(f"{v} ({c})" for v, c in rows)
                out = f"{table}.{column} 고유값 {total}개 중 {len(rows)}개 (값 (행수)): {vals}"
    finally:
        con.close()
    log_event("db", "tool", trace_id=s.trace_id, tool="probe_values", table=table, column=column, search=search)
    return out + f"\n(probe {s.probe_count}/{cfg.probe_limit})"


def run_template_impl(name: str, params: dict | None = None) -> str:
    if (stop := _gate()) is not None:
        return stop
    templates = get_knowledge().templates()
    if name not in templates:
        return f"[실패] 없는 템플릿: {name}. 사용 가능: {', '.join(templates)}"
    sql = templates[name]
    need = sorted(set(_PARAM.findall(sql)))
    params = dict(params or {})
    missing = [p for p in need if p not in params]
    if missing:
        return f"[실패] 템플릿 {name}에 필요한 파라미터가 없다: {', '.join(missing)} (필요: {', '.join(need)})"
    return _execute(f"run_template:{name}", sql, {p: params[p] for p in need})


def run_sql_impl(sql: str) -> str:
    if (stop := _gate()) is not None:
        return stop
    return _execute("run_sql", sql)


# ---------------- LangChain 툴 (docstring = LLM이 보는 설명) ----------------
@tool
def list_tables() -> str:
    """조회 가능한 테이블 목록과 한 줄 설명을 돌려준다.
    언제: 어떤 테이블에 필요한 데이터가 있는지 모를 때 가장 먼저.
    언제 안 씀: 시스템 프롬프트의 스키마 yaml만으로 테이블을 이미 알 때."""
    return list_tables_impl()


@tool
def describe_table(table: str) -> str:
    """테이블의 실제 컬럼명·타입·설명·조인 키를 돌려준다.
    언제: SQL을 쓰기 전에 컬럼명이 확실하지 않을 때, 'no such column' 오류가 났을 때.
    예: describe_table(table="wafer_history")"""
    return describe_table_impl(table)


@tool
def probe_values(table: str, column: str, search: str | None = None, limit: int = 20) -> str:
    """컬럼에 실제로 있는 값(빈도순)을 확인한다. 날짜 컬럼은 최소~최대 범위를 준다.
    언제(반드시):
      - SQL의 WHERE에 문자열이나 코드값(설비 ID, 챔버, 센서, 결함 유형, 이벤트 유형 등)을 넣기 전에, 그 값이 실제로 있는지 확인한다.
      - 결과가 0건이면 조건에 쓴 값을 이 툴로 다시 확인한다.
    ID처럼 값이 많은 컬럼(wafer_id, lot_id)은 search(부분 문자열)가 필요하다.
    예: probe_values(table="equipment", column="chamber")
        probe_values(table="lot", column="lot_id", search="LT1120")"""
    return probe_values_impl(table, column, search, limit)


@tool
def run_template(name: str, params: dict) -> str:
    """fab_ontology.yaml의 query_templates에 있는 검증된 정형 쿼리를 파라미터 바인딩으로 실행한다.
    언제: 요청이 템플릿과 정확히 맞을 때 (직접 SQL보다 우선).
      - sensor_meta: {"step_id": "ETCH_GATE"} — 공정의 센서 메타·스펙
      - chamber_yield: {"step_id": ..., "start": "2026-11-16", "end_exclusive": "2026-11-23"} — 설비·챔버별 수율
      - lot_yield: {"lot_id": "LT1120-02"} — Lot 수율
    결과 형식은 run_sql과 같다."""
    return run_template_impl(name, params)


@tool
def run_sql(sql: str) -> str:
    """SQLite SELECT 1문을 실행하고 건수·컬럼·앞 10행을 돌려준다. 이 결과가 최종 답의 데이터가 된다.
    규칙: SELECT(WITH 포함)만, 허용 테이블만, LIMIT는 자동 적용된다.
    실패하면 오류 종류와 다음 행동, 이전 시도 목록을 돌려준다. 같은 실수를 반복하지 말 것.
    조건값(문자열·코드값)은 probe_values로 확인한 값만 쓴다."""
    return run_sql_impl(sql)


TOOLS = [list_tables, describe_table, probe_values, run_template, run_sql]
