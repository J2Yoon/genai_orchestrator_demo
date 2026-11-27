"""분석 agent 툴 6종 (plan.md 3.3).

- 실패는 예외가 아니라 LLM이 읽을 문자열로 돌려준다.
- 상한·시간 예산·안전장치는 코드가 강제한다.
- DB 결과는 크기와 상관없이 항상 data_id(=result_id)로 등록 → 계산은 run_python에서 load(data_id)로.
  LLM에는 행 수·컬럼·샘플만 보여 준다(원자료를 컨텍스트에 넣지 않음).
"""
import io
import json
import re
from pathlib import Path

import pandas as pd
from langchain_core.tools import StructuredTool
from pydantic import ValidationError

from agents.analysis_agent import ids
from agents.analysis_agent import state as st
from agents.analysis_agent.sandbox import run_code
from agents.analysis_agent.settings import get_analysis_settings
from contracts import store
from contracts.analysis_schema import AnalysisRecord
from contracts.client import call_agent, format_for_llm
from contracts.log_utils import log_event
from rag.index import search_text

SKILLS_DIR = Path(__file__).resolve().parent / "skills"
_CSV_BLOCK = re.compile(r"```csv\s*\n(.*?)```", re.S)
_HEAD_LINES = re.compile(r"^\s*\[(조건|가정)\].*$", re.M)
_DOC_ID = re.compile(r"^\[([A-Z]{2,4}-[A-Z]{2,5}-\d{3})\] ([^—\n]+)", re.M)  # 검색 결과 머리: [SOP-YLD-002] 제목 — 절



def _budget() -> str | None:
    s = st.current()
    cfg = get_analysis_settings()
    if s.elapsed() > cfg.request_budget:
        return (f"[중단] 요청 시간 예산({cfg.request_budget}초)을 넘었다. 더 조회·계산하지 말고 "
                "지금까지의 결과로 결론을 정리하라(한계에 '시간 부족'을 적을 것).")
    return None


def _register(df: pd.DataFrame, source: str, description: str, data_id: str | None = None) -> st.DataItem:
    s = st.current()
    did = data_id or store.save_result(s.trace_id or "tr-analysis", df)
    item = st.DataItem(did, source, description, len(df), [str(c) for c in df.columns])
    s.data[did] = item
    return item


def _preview(df: pd.DataFrame, n: int = 5) -> str:
    return df.head(n).to_csv(index=False).strip()


# ---------------- skill ----------------
def skill_catalog() -> dict[str, str]:
    """{이름: 한 줄 설명} — frontmatter의 description."""
    out = {}
    for p in sorted(SKILLS_DIR.glob("*.md")):
        text = p.read_text(encoding="utf-8")
        m = re.search(r"^description:\s*(.+)$", text, re.M)
        out[p.stem] = m.group(1).strip() if m else ""
    return out


def read_skill_impl(name: str) -> str:
    path = SKILLS_DIR / f"{name}.md"
    if name not in skill_catalog() or not path.exists():
        return f"[실패] 없는 skill: {name}. 사용 가능: {', '.join(skill_catalog())}"
    s = st.current()
    if name not in s.skills_read:
        s.skills_read.append(name)
    text = path.read_text(encoding="utf-8")
    body = text.split("---", 2)[2].strip() if text.startswith("---") else text
    s.evidence_text.append(body)  # skill의 기준값(제품 기준선 91.5/89.0, 판정 문턱)을 인용하는 것은 근거 있는 숫자
    return body


# ---------------- DB ----------------
# DB agent에 닿지 못한 실패 — 지시문을 바꿔도 소용없다 (시간 초과·쿼리 오류는 조건을 바꾸면 될 수 있어 다시 시도 허용)
UNREACHABLE_CODES = ("AGENT_DOWN", "AGENT_HTTP", "BAD_CONTRACT", "CONTRACT_MISMATCH")
_UNREACHABLE_STOP = ("[중단] DB에 연결할 수 없어 더 조회하지 않는다. call_db_agent를 다시 부르지 말 것. "
                     "이미 받은 데이터(사용 가능: {have})가 있으면 그것으로 결론을 내고 '가정과 한계'에 '일부 데이터를 조회하지 못함'을 적어라. "
                     "받은 데이터가 없으면 최종 답을 '[시스템 오류]'로 시작해 한 줄로 끝내라 — '[정보 부족]'이 아니다.")


def call_db_agent_impl(task: str) -> str:
    if (stop := _budget()) is not None:
        return stop
    s = st.current()
    cfg = get_analysis_settings()
    with s.lock:  # 한 응답의 DB 요청 여러 개는 동시에 실행된다 → 상한 검사와 증가를 한 번에 (docs/parallel_calls_plan.md)
        over = s.db_calls >= cfg.db_call_limit
        if not over:
            s.db_calls += 1
        n = s.db_calls
    if over:
        return (f"[상한] DB 호출 상한({cfg.db_call_limit}회)에 도달했다. 이미 받은 data_id로 계산하라. "
                f"사용 가능: {', '.join(s.data) or '(없음)'}")
    if s.db_unreachable:  # 이미 DB에 닿지 못했다 — 같은 요청 안에서 다시 불러도 같다 (B47: 5번 되풀이함)
        with s.lock:
            s.db_calls -= 1  # 실제로 부르지 않았다
        return _UNREACHABLE_STOP.format(have=", ".join(s.data) or "(없음)")
    resp = call_agent("db", task)
    log_event("analysis", "db_call", trace_id=s.trace_id, n=n, task=task, status=resp.status,
              error_kind=resp.error_kind)
    if resp.status != "ok":
        text = format_for_llm(resp, "db")
        if (resp.error_kind or "system") == "system":
            s.db_system_errors.append(resp.error_code or "INTERNAL")  # 응답 종류는 이 기록으로 코드가 정한다 (handler.build_response)
            if resp.error_code in UNREACHABLE_CODES:
                s.db_unreachable = resp.error_code
                text += "\n" + _UNREACHABLE_STOP.format(have=", ".join(s.data) or "(없음)")
        if resp.error_kind == "missing_info":
            s.db_missing_info = resp.error or text
            text += ("\n→ 네 지시문(task)에 그 정보가 있으면 넣어서 다시 요청하라. 없으면 추측하지 말고 "
                     "최종 답을 '[정보 부족] …'으로 시작해 빠진 항목을 그대로 전달하라.")
        return text

    s.db_missing_info = ""
    s.db_notes.extend(resp.trace_notes)  # DB의 판단 근거(실제 실행한 조건)를 최종 응답까지 이어서 (U0)
    heads = "\n".join(m.group(0).strip() for m in _HEAD_LINES.finditer(resp.result))
    rid = next((a.id for a in resp.artifacts if a.kind == "result"), None) or resp.result_id
    df: pd.DataFrame | None = None
    if rid:
        try:
            df = store.load_result(rid)
        except store.StoreError:
            df = None
    if df is None:
        m = _CSV_BLOCK.search(resp.result or "")
        if m:
            df = pd.read_csv(io.StringIO(m.group(1)))
            rid = None
    s.db_text.append(resp.result)
    if df is None:
        s.evidence_text.append(resp.result)
        return f"{resp.result}\n(표 형태 결과가 없어 data_id를 만들지 않았다)"
    item = _register(df, "db", task, rid)
    s.evidence_text.append(resp.result)  # [조건] 줄의 공정·설비 이름도 근거로 인정
    s.evidence_text.append(df.to_csv(index=False))
    return (f"{heads}\n" if heads else "") + (
        f"data_id: {item.data_id}  ({item.rows}행)\n컬럼: {', '.join(item.columns)}\n"
        f"샘플 5행:\n{_preview(df)}\n→ 계산은 run_python에서 load('{item.data_id}')로 하라.")


def describe_data_impl(data_id: str) -> str:
    s = st.current()
    if data_id not in s.data:
        return f"[실패] 이번 요청에서 받은 data_id가 아니다: {data_id}. 사용 가능: {', '.join(s.data) or '(없음)'}"
    df = store.load_result(data_id)
    num = df.select_dtypes("number")
    desc = num.describe().T.round(3).to_string() if not num.empty else "(숫자 컬럼 없음)"
    dtypes = ", ".join(f"{c}:{t}" for c, t in df.dtypes.astype(str).items())
    return f"{data_id}: {len(df)}행 × {df.shape[1]}열\n타입: {dtypes}\n기초 통계:\n{desc}\n앞 5행:\n{_preview(df)}"


# ---------------- 계산 ----------------
def run_python_impl(code: str) -> str:
    if (stop := _budget()) is not None:
        return stop
    s = st.current()
    cfg = get_analysis_settings()
    if s.python_runs >= cfg.python_run_limit:
        return f"[상한] 계산 실행 상한({cfg.python_run_limit}회)에 도달했다. 지금까지의 결과로 결론을 정리하라."
    s.python_runs += 1
    r = run_code(code, list(s.data), s.trace_id, timeout=cfg.python_timeout, max_chars=cfg.python_output_chars)
    log_event("analysis", "python", trace_id=s.trace_id, n=s.python_runs, ok=r.ok, code=code, error=r.error[:300])
    for sv in r.saved:
        df = store.load_result(sv["data_id"])
        s.data[sv["data_id"]] = st.DataItem(sv["data_id"], "python", sv["description"], sv["rows"], [str(c) for c in df.columns])
    if r.output:
        s.evidence_text.append(r.output)
    if not r.ok:
        return (r.output + "\n" if r.output else "") + f"[실패] {r.error}\n코드를 고쳐 다시 실행하라."
    saved = "".join(f"\n저장됨: {x['data_id']} ({x['rows']}행, {x['description']})" for x in r.saved)
    return (r.output or "(출력 없음 — 결과를 print 하라)") + saved


# ---------------- 문서 ----------------
def search_docs_impl(query: str) -> str:
    s = st.current()
    s.docs_searched.append(query)
    out = search_text(query, k=3)
    for doc_id, title in _DOC_ID.findall(out):  # 실제로 나온 문서만 근거로 (U0)
        label = f"{doc_id} {title.strip()}"
        if label not in s.docs_found:
            s.docs_found.append(label)
    s.evidence_text.append(out)  # 문서의 기준값(킬러 비율, 스펙 등)을 인용하는 것은 근거 있는 숫자
    return out


# ---------------- 차트 ----------------
CHART_LIMIT = 2


def make_chart_impl(data_id: str, chart_type: str, x: str, y: list[str], title: str, unit: str = "",
                    reference_lines: list[dict] | None = None) -> str:
    """차트 사양을 저장한다. 값은 LLM이 아니라 data_id의 실제 데이터에서 코드가 뽑는다."""
    s = st.current()
    if len(s.charts) >= CHART_LIMIT:
        return f"[상한] 차트는 요청당 {CHART_LIMIT}개까지다. 이미 만든 차트로 충분하다."
    if data_id not in s.data:
        return f"[실패] 이번 요청에서 받은 data_id가 아니다: {data_id}. 사용 가능: {', '.join(s.data) or '(없음)'}"
    if chart_type not in ("line", "bar"):
        return "[실패] chart_type은 line(추이) 또는 bar(비교)만 된다."
    df = store.load_result(data_id)
    y = [c for c in (y if isinstance(y, list) else [y]) if c]
    missing = [c for c in [x, *y] if c not in df.columns]
    if missing or not y:
        return f"[실패] 없는 컬럼: {missing or 'y 없음'}. 컬럼: {', '.join(map(str, df.columns))}"
    if len(y) > 4:
        return "[실패] y 컬럼은 4개까지(계열이 많으면 읽기 어렵다). 핵심만 고르라."
    non_num = [c for c in y if not pd.api.types.is_numeric_dtype(df[c])]
    if non_num:
        return f"[실패] y는 숫자 컬럼이어야 한다: {non_num}"
    if len(df) > store.CHART_MAX_POINTS:
        return (f"[실패] {len(df)}행은 차트로 그리기에 많다({store.CHART_MAX_POINTS}행 이하). "
                "run_python으로 일별·그룹별 집계해 save()한 data_id로 다시 만들라.")
    rows = df[[x, *y]].copy()
    rows[y] = rows[y].round(2)
    refs = []
    for r in reference_lines or []:
        try:
            refs.append({"label": str(r.get("label", ""))[:40], "value": float(r["value"])})
        except (KeyError, TypeError, ValueError):
            continue
    spec = {"type": chart_type, "title": title[:80], "x": x, "y": y, "unit": unit[:12],
            "reference_lines": refs[:3], "source_data_id": data_id,
            "rows": json.loads(rows.to_json(orient="records", force_ascii=False))}
    cid = store.save_chart(s.trace_id or "tr-analysis", spec)
    s.charts.append((cid, title[:80]))
    return f"차트 저장: {cid} ({chart_type}, {len(rows)}점). 최종 답에서 이 차트를 언급하면 화면에 그려진다."


MAKE_CHART_DOC = """결론을 보여주는 차트를 만든다(화면에 그려진다). 값은 data_id의 실제 데이터에서 코드가 뽑는다.
언제: 결론이 '추이'(시간에 따라 변함)나 '비교'(그룹 간 차이)일 때 1~2개. 원인 분석이면 보통
  ① 원인 챔버 vs 다른 챔버의 일별 수율 또는 센서 추이(line) ② 그룹별 수율 비교(bar) 중 하나면 충분하다.
언제 안 씀: 숫자 한두 개로 끝나는 답, 정보 부족.
준비: run_python으로 그릴 표를 집계해 save(df, '설명')로 저장한 data_id를 쓴다 (500행 이하, 넓은 형식: x 컬럼 + 계열별 y 컬럼).
인자: chart_type='line'|'bar', x=가로축 컬럼, y=[계열 컬럼들(최대 4)], title, unit(예: '%', 'W'),
  reference_lines=[{"label": "WARN", "value": 14.0}] 처럼 기준선(선택)."""


# ---------------- 저장 ----------------
_NUM = re.compile(r"-?\d+(?:\.\d+)?")


def _missing_conclusion(rec: AnalysisRecord, evidence: str, no_sensor: bool = False, db_text: str = "") -> list[str]:
    """결론 기록에 빠진 칸 (v1.3). 원인을 찾았다면 원인·시작 시점, 센서를 조회했다면 원인 센서, 핵심 수치는 근거에 있는 값."""
    out = []
    if rec.verdict == "cause_found" and rec.type == "root_cause":
        if not rec.root_cause:
            out.append("verdict=cause_found 인데 root_cause가 없다")
        if not rec.onset:
            out.append("verdict=cause_found 인데 onset(이상 시작일)이 없다")
    rc = rec.root_cause
    if rc and not rc.sensor and not no_sensor:
        seen = sorted(i for i in ids.sensor_ids() if re.search(rf"(?<![A-Z_]){re.escape(i)}(?![A-Z_])", db_text))
        if seen:
            out.append(f"센서 데이터({', '.join(seen[:4])})를 조회했는데 root_cause.sensor(원인 센서)가 없다 — "
                       "원인 센서를 적거나, 센서가 원인이 아니면 sensor에 'NONE'")
    ev = {float(n) for n in _NUM.findall(evidence)}
    bad = [f"{k.label}={k.value:g}" for k in rec.key_numbers if float(k.value) not in ev]
    if bad:
        out.append(f"key_numbers 값이 조회·계산 결과에 없다: {', '.join(bad)} (run_python으로 계산해 print한 값을 쓸 것)")
    return out


def save_analysis_impl(record: dict) -> str:
    s = st.current()
    data = dict(record or {})
    data["analysis_id"] = store.new_id(s.trace_id or "tr-analysis", "analysis")  # ID는 코드가 정한다
    if s.skills_read and not data.get("skill"):
        data["skill"] = s.skills_read[0]
    data["source_result_ids"] = [x for x in data.get("source_result_ids", []) if x in s.data] or list(s.data)[:5]
    try:
        rec = AnalysisRecord.model_validate(data)
    except ValidationError as e:
        errs = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:6])
        return f"[실패] 형식 오류: {errs}\n스키마에 맞게 고쳐 다시 저장하라."
    # 결론 칸 (v1.3, docs/conclusion_schema_plan.md): 빠뜨림을 저장 단계에서 막는다
    no_sensor = bool(rec.root_cause and str(rec.root_cause.sensor or "").strip().upper() in ("NONE", "없음"))
    if no_sensor:
        rec.root_cause.sensor = None
    missing = _missing_conclusion(rec, s.evidence(), no_sensor, db_text="\n".join(s.db_text))
    if missing:
        return "[실패] " + " / ".join(missing) + "\n채워서 다시 저장하라."
    # ID 정규화: 공정·센서·챔버를 ontology의 실제 ID로 (B37 'ILD CMP' → CMP_ILD, B39 RF_REFL_PWR_mean → RF_REFL_PWR + stat)
    changes, id_errors = ids.normalize_record(rec)
    if id_errors:
        return ("[실패] " + " / ".join(id_errors) + "\n이름이 아니라 위 후보 중의 ID로 고쳐 다시 저장하라. "
                "통계(평균·최대)는 센서 이름에 붙이지 말고 stat 칸에 적는다.")
    s.id_fixes.extend(changes)
    # 이름 대조: 원인 설비·챔버·센서는 실제로 조회한 데이터에 나온 값이어야 한다 (환각 방지)
    ev = s.evidence()
    names = [t.sensor for t in rec.thresholds]
    if rec.root_cause:
        names += [rec.root_cause.eqp_id, rec.root_cause.chamber, rec.root_cause.step, rec.root_cause.sensor]
    unseen = [n for n in names if n and n not in ev]
    if unseen:
        return (f"[실패] 조회한 데이터에 나오지 않은 이름: {', '.join(unseen)}. "
                "실제 데이터에 있는 설비·챔버·센서 이름을 쓰거나, 그 데이터를 먼저 조회하라.")
    store.save_analysis(rec)
    s.analysis_ids.append(rec.analysis_id)
    return f"저장 완료: analysis_id {rec.analysis_id} (verdict={rec.verdict}). 최종 답의 끝에 이 ID를 적을 것."


SAVE_ANALYSIS_DOC = """분석 결과를 구조화해서 저장한다(코드 생성 agent와 평가가 이 값을 읽는다). 결론이 나면 최종 답을 쓰기 전에 **반드시 한 번** 호출한다.
record 형식 (JSON):
{
  "type": "root_cause" | "threshold" | "defect_pattern" | "event_impact" | "trend" | "correlation",
  "verdict": "cause_found" | "no_effect" | "inconclusive",
  "period": {"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"},
  "root_cause": {"step": "...", "eqp_id": "...", "chamber": "...", "sensor": "원인 센서 ID" | "NONE", "stat": "mean",
                 "evidence": "한 줄"}   ← 원인을 특정했을 때만, 아니면 null. 센서를 조회했으면 sensor 필수(원인이 센서가 아니면 "NONE")
  "onset": "YYYY-MM-DD" | null,                  ← 이상이 시작된 날 (원인을 찾았으면 필수)
  "key_numbers": [{"label": "CH-B 수율", "value": 0.0, "unit": "%"}],   ← 답의 핵심 수치 1~4개. 값은 조회·계산 출력 그대로
  "thresholds": [{"sensor": "...", "stat": "mean", "unit": "W", "warn": 0.0, "hold": 0.0, "window": 3, "min_hits": 2,
                  "method": "계산 방법 한 줄", "recipe_usl": 0.0}],   ← 인터록 기준을 도출했을 때만
  "defect_signature": {"class": "PARTICLE", "map_pattern": "EDGE", "bin": 7} | null,
  "source_result_ids": ["근거 data_id"],
  "assumptions": ["적용한 가정"]
}
규칙: warn ≤ hold ≤ recipe_usl. 이름(설비·챔버·센서)은 조회한 데이터에 나온 그대로. analysis_id는 쓰지 않는다(자동).
최종 답은 이 기록을 문장으로 옮긴다: 기록의 설비·챔버·원인 센서·결함 유형·시작일을 결론·근거에 빠짐없이 적는다(코드가 대조한다)."""


def build_tools() -> list[StructuredTool]:
    catalog = "\n".join(f"  - {k}: {v}" for k, v in skill_catalog().items())
    return [
        StructuredTool.from_function(read_skill_impl, name="read_skill", description=(
            "분석 방법(skill) 문서를 읽는다. 분석을 시작하기 전에 질문에 맞는 skill을 하나 골라 먼저 읽고, 그 절차를 따른다.\n"
            f"사용 가능한 skill:\n{catalog}")),
        StructuredTool.from_function(call_db_agent_impl, name="call_db_agent", description=(
            "DB agent에 데이터를 요청한다(조회 전용). 결과는 data_id로 등록되고 샘플만 보인다.\n"
            "task 작성: 필요한 컬럼·대상·기간을 구체적으로, 날짜는 YYYY-MM-DD로, 웨이퍼 단위 원자료면 '웨이퍼별'이라고 명시. "
            "큰 결과도 받을 수 있지만(전체가 data_id로 저장됨) 필요한 공정·설비·센서·기간·컬럼만 요청한다 — 웨이퍼 1행으로 피벗하면 행이 줄어 빠르다. "
            "집계만 필요하면 집계(일별·설비별 등)로 요청한다. 한 번에 필요한 컬럼을 모두 요청해 호출 수를 줄인다(요청당 상한 있음).\n"
            "SQL을 쓰지 말고 자연어로 쓴다. 예: '2026-11-16 ~ 2026-11-22 ETCH_GATE를 진행한 웨이퍼별 설비, 챔버, track_in, 수율(yield_pct), 제품'")),
        StructuredTool.from_function(describe_data_impl, name="describe_data", description=(
            "data_id의 컬럼 타입·기초 통계·앞 5행을 본다. 계산 코드를 쓰기 전에 컬럼 이름과 값의 형태를 확인할 때.")),
        StructuredTool.from_function(run_python_impl, name="run_python", description=(
            "pandas로 계산한다. 숫자는 반드시 이 툴로 계산한다(직접 암산하지 않는다).\n"
            "쓸 수 있는 것: pd, np, stats(scipy.stats), load(data_id) → DataFrame, save(df, '설명') → 새 data_id, "
            "die_yield(df, by=None) → 집계 수율 SUM(good_die)/SUM(total_die)*100 (by=그룹 열이면 그룹별). "
            "설비·챔버·기간·일별 수율은 반드시 die_yield로 낸다 — yield_pct 단순 평균 금지(SOP). "
            "결과는 print로 출력(필요한 것만 요약해서). import는 pandas·numpy·scipy·math·statistics 등만, 파일·OS 접근 불가.")),
        StructuredTool.from_function(search_docs_impl, name="search_docs", description=(
            "사내 문서(설비 매뉴얼, 결함 분류 가이드, Troubleshooting, 수율 분석 SOP, PM 기준, FDC 인터록 정책)를 검색한다. "
            "원인 해석·조치·기준값의 근거가 필요할 때. 인용할 때는 [doc_id]를 적는다.")),
        StructuredTool.from_function(make_chart_impl, name="make_chart", description=MAKE_CHART_DOC),
        StructuredTool.from_function(save_analysis_impl, name="save_analysis", description=SAVE_ANALYSIS_DOC),
    ]
