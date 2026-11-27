"""진행 상태 이벤트 (docs/progress_plan.md) — 화면에 '지금 무엇을 하는 중'을 보여 주기 위한 기록.

- agent들은 다른 프로세스라 trace_id별 파일 하나를 같이 쓴다: shared/progress/<trace_id>.jsonl (한 줄 = 한 이벤트)
- 이벤트: {ts, agent, depth, kind(start|end|info), step, label, detail, status, elapsed_ms}
- 감사 로그(보안용)와 별개. SQL·코드 전문 같은 내부 내용은 넣지 않고 표 이름·skill 이름 정도만 detail로.
- 기록 실패가 실제 작업을 막지 않는다.
"""
import json
import re
import threading
import time
from pathlib import Path
from typing import Any

from contracts.config import get_settings

_TRACE = re.compile(r"^[A-Za-z0-9_-]{4,80}$")
_lock = threading.Lock()
KEEP_SECONDS = 24 * 3600
FLOW_KEEP_DAYS_DEFAULT = 14  # 흐름도 재생용 보관 (docs/agent_flow_plan.md) — 24시간 지난 진행 기록을 flow/로 옮겨 둔다

AGENT_NAME = {"main": "Main", "db": "DB agent", "analysis": "분석 agent", "codegen": "코드 생성 agent"}

SKILL_NAME = {
    "root_cause_commonality": "원인 분석(공통성)",
    "sensor_correlation": "상관성 분석",
    "sensor_threshold": "인터록 기준값 분석",
    "event_impact": "이벤트 영향 분석",
    "yield_trend": "수율 추이·비교",
    "defect_pattern": "결함 패턴 분석",
}

# (agent, 도구) → 사람이 읽는 문구. 없으면 도구 이름
TOOL_LABEL = {
    ("main", "call_db_agent"): "DB agent 호출 중",
    ("main", "call_analysis_agent"): "분석 agent 호출 중",
    ("main", "call_codegen_agent"): "코드 생성 agent 호출 중",
    ("db", "list_tables"): "테이블 목록 확인 중",
    ("db", "describe_table"): "스키마 확인 중",
    ("db", "probe_values"): "조건값 확인 중",
    ("db", "run_template"): "정형 쿼리 실행 중",
    ("db", "run_sql"): "쿼리 실행 중",
    ("analysis", "read_skill"): "분석 방법(skill) 확인 중",
    ("analysis", "call_db_agent"): "DB agent에 데이터 요청 중",
    ("analysis", "describe_data"): "받은 데이터 확인 중",
    ("analysis", "run_python"): "계산 중",
    ("analysis", "search_docs"): "사내 문서 검색 중",
    ("analysis", "make_chart"): "차트 만드는 중",
    ("analysis", "save_analysis"): "분석 결과 정리 중",
    ("codegen", "db_call"): "설비·센서 정보 조회 중",
    ("codegen", "build"): "빌드 중",
    ("codegen", "test"): "단위 테스트 실행 중",
    ("codegen", "replay"): "과거 데이터로 재생 검증 중",
}


# LLM이 생각하는 동안(도구 사이) 보여 줄 문구: (첫 호출, 도구 결과를 받은 뒤)
THINK_LABEL = {
    "main": ("요청 해석 중", "결과 확인 중"),
    "db": ("쿼리 작성 중", "결과 확인 중"),
    "analysis": ("분석 계획 중", "결과 확인 중"),
}


def thinking(agent: str, messages: list) -> None:
    """모델 호출 직전. 마지막 메시지가 도구 결과면 '결과 확인 중', 아니면 첫 단계 문구."""
    first, after = THINK_LABEL.get(agent, ("생각 중", "결과 확인 중"))
    last = messages[-1] if messages else None
    emit("info", "think", after if getattr(last, "type", "") == "tool" else first)


_SNAKE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")  # 내부 컬럼·테이블 이름 (wafer_id, track_in …)
_LOWER_WORD = re.compile(r"(?<![A-Za-z0-9_-])[a-z][a-z0-9_]*(?![A-Za-z0-9_-])")  # 소문자 영단어 (equipment, chamber …) — ID는 대문자
_PAREN_IDS = re.compile(r"\([^()]*\b[a-z][a-z0-9]*_[a-z0-9_]+[^()]*\)")  # 컬럼 이름이 든 괄호 덧붙임


def plain_task(task: str, limit: int = 48) -> str:
    """하위 agent에 보낸 지시문을 화면용으로 짧게 (U2). 내부 컬럼·테이블 이름 나열은 빼고, 날짜·설비·센서 ID는 둔다.
    예: '2026-11-09 ~ 2026-11-22 기간에 투입된 웨이퍼별로 다음 컬럼을 조회: wafer_id, lot_id, …'
        → '2026-11-09 ~ 2026-11-22 기간에 투입된 웨이퍼별로'"""
    t = str(task or "")
    if "[Main 해석]" in t:  # DB에 세 칸으로 보낸 형식 (T5 C 방식) — 화면에는 Main 해석 한 문장
        t = t.split("[Main 해석]", 1)[1]
    t = " ".join(t.split())
    head, sep, tail = t.partition(":")
    if sep and len(_SNAKE.findall(tail)) >= 2:  # '…조회: a_b, c_d, …' 같은 컬럼 나열은 통째로 뺀다
        t = head
    t = _PAREN_IDS.sub("", t)
    t = _SNAKE.sub("", t)
    t = _LOWER_WORD.sub("", t)
    t = re.sub(r"(\s*,\s*)+(?=[\s,]*[가-힣A-Z0-9])", ", ", t)   # 빈 자리만 남은 쉼표 정리
    t = re.sub(r"(^|\s)[,\s]+", r"\1", t)                      # 단어 앞에 남은 쉼표
    t = re.sub(r",\s*(?=[가-힣]+\s*(목록|조회|$))", " ", t)      # '설비의 , 목록' → '설비의 목록'
    t = re.sub(r"\(\s*[,\s]*\)", "", t)
    t = re.sub(r"^\s*테이블에서\s*", "", t)  # 영문 테이블 이름이 빠지고 남은 말머리
    t = re.sub(r"\s{2,}", " ", t).strip(" ,.:·-")
    for w in ("다음 컬럼을 조회", "다음 컬럼", "컬럼을 조회", "조회", "테이블에서"):
        if t.endswith(w):
            t = t[: -len(w)].rstrip(" ,.:")
    return (t[:limit] + "…") if len(t) > limit else t


def _detail(agent: str, tool: str, args: Any) -> str:
    """화면에 붙일 짧은 설명 — 내부 내용(SQL·코드) 없이."""
    a = args if isinstance(args, dict) else {}
    if tool == "read_skill":
        n = str(a.get("name", ""))
        return SKILL_NAME.get(n, n)
    if tool == "describe_table":
        return str(a.get("table", a.get("table_name", "")))
    if tool == "probe_values":
        return ".".join(str(a[k]) for k in ("table", "column") if a.get(k))
    if tool == "run_template":
        return ""  # 템플릿 이름(sensor_meta 등)은 내부 이름이라 보이지 않는다 (U2)
    if tool == "search_docs":
        return str(a.get("query", ""))[:40]
    if tool == "db_call" and a.get("purpose"):
        return str(a["purpose"])  # 코드 생성의 정해진 조회는 고정 문구 (U2)
    if tool.startswith("call_") or tool == "db_call":
        return plain_task(a.get("task", ""))
    if tool in ("build", "test", "replay") and a.get("step") == "configure":
        return "빌드 준비"
    return ""


def tool_label(agent: str, tool: str) -> str:
    return TOOL_LABEL.get((agent, tool), tool)


_CLIENT_TRACE = re.compile(r"^tr-[0-9a-f]{10}$")


def valid_client_trace(trace_id: str | None) -> bool:
    """화면이 만든 요청 번호: new_trace_id()와 같은 형식이고 아직 쓰이지 않은 것만 받는다 (남의 진행 기록에 섞이지 않게)."""
    if not trace_id or not _CLIENT_TRACE.match(trace_id):
        return False
    p = path_for(trace_id)
    return p is not None and not p.exists()


def progress_dir() -> Path:
    return get_settings().shared_dir / "progress"


def path_for(trace_id: str) -> Path | None:
    return progress_dir() / f"{trace_id}.jsonl" if trace_id and _TRACE.match(trace_id) else None


def flow_dir() -> Path:
    return get_settings().shared_dir / "flow"


def flow_keep_seconds() -> float:
    import os

    try:
        return max(0.0, float(os.getenv("FLOW_KEEP_DAYS", FLOW_KEEP_DAYS_DEFAULT))) * 86400
    except ValueError:
        return FLOW_KEEP_DAYS_DEFAULT * 86400


def _prune(d: Path) -> None:
    """24시간 지난 진행 기록: 이벤트(jsonl)는 흐름도 재생용으로 flow/에 옮기고, 소유·취소 표시는 지운다.
    flow/는 FLOW_KEEP_DAYS(기본 14일)가 지나면 지운다."""
    now = time.time()
    cutoff = now - KEEP_SECONDS
    keep = flow_keep_seconds()
    fd = flow_dir()
    for p in [*d.glob("*.jsonl"), *d.glob("*.owner"), *d.glob("*.cancel")]:  # 취소 표시도 같은 주기 (U7)
        try:
            if p.stat().st_mtime >= cutoff:
                continue
            if p.suffix == ".jsonl" and keep > KEEP_SECONDS:
                fd.mkdir(parents=True, exist_ok=True)
                p.replace(fd / p.name)
            else:
                p.unlink()
        except OSError:
            pass
    if fd.exists():
        for p in fd.glob("*.jsonl"):
            try:
                if p.stat().st_mtime < now - keep:
                    p.unlink()
            except OSError:
                pass


def emit(kind: str, step: str, label: str, detail: str = "", status: str = "", elapsed_ms: int | None = None,
         *, trace_id: str | None = None, agent: str | None = None, depth: int | None = None, eta: dict | None = None) -> None:
    """현재 요청(contextvars)의 진행 파일에 한 줄. 요청 밖이면 아무것도 안 한다."""
    from contracts.context import _depth, _trace_id, get_agent

    trace_id = trace_id or _trace_id.get()
    p = path_for(trace_id or "")
    if p is None:
        return
    ev = {"ts": round(time.time(), 3), "agent": agent or get_agent(), "depth": _depth.get() if depth is None else depth,
          "kind": kind, "step": step, "label": label}
    if detail:
        ev["detail"] = detail
    if status:
        ev["status"] = status
    if elapsed_ms is not None:
        ev["elapsed_ms"] = elapsed_ms
    if eta:
        ev["eta"] = eta
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        new = not p.exists()
        with _lock, p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        if new:
            _prune(p.parent)
    except OSError:
        pass


def tool_start(agent: str, tool: str, args: Any) -> None:
    eta = None
    if agent == "main" and tool.startswith("call_") and tool.endswith("_agent"):  # 하위 agent 호출 → 예상 시간 (U1)
        eta = expected_seconds(tool[len("call_"):-len("_agent")])
    emit("start", tool, tool_label(agent, tool), _detail(agent, tool, args), eta=eta)


# ---------------- 예상 시간 (U1) ----------------
# 실제 소요 기록(각 agent 서버의 invoke 로그)에서 최근 14일 성공 요청의 중앙값·90% 값. 기록이 적으면 기본값.
ETA_DEFAULT = {"db": (10, 25), "analysis": (180, 360), "codegen": (70, 120)}
ETA_MIN_SAMPLES = 5
ETA_DAYS = 14
_ETA_TTL = 600
_eta_cache: dict[str, tuple[float, dict]] = {}


def expected_seconds(agent: str) -> dict | None:
    """{'p50': 초, 'p90': 초, 'n': 표본 수, 'source': 'log'|'default'} — 화면의 '보통 N~M분 걸립니다'."""
    hit = _eta_cache.get(agent)
    if hit and time.time() - hit[0] < _ETA_TTL:
        return hit[1]
    from datetime import datetime, timedelta

    from contracts.log_utils import read_events

    secs: list[float] = []
    try:
        since = datetime.now().date() - timedelta(days=ETA_DAYS)
        secs = [e["elapsed_ms"] / 1000 for e in read_events(agent, since=since, event="invoke")
                if e.get("status") == "ok" and isinstance(e.get("elapsed_ms"), (int, float))]
    except OSError:
        secs = []
    if len(secs) >= ETA_MIN_SAMPLES:
        secs.sort()
        out = {"p50": round(secs[len(secs) // 2]), "p90": round(secs[min(len(secs) - 1, int(len(secs) * 0.9))]),
               "n": len(secs), "source": "log"}
    elif agent in ETA_DEFAULT:
        p50, p90 = ETA_DEFAULT[agent]
        out = {"p50": p50, "p90": p90, "n": len(secs), "source": "default"}
    else:
        return None
    _eta_cache[agent] = (time.time(), out)
    return out


def tool_end(agent: str, tool: str, status: str, elapsed_ms: int) -> None:
    emit("end", tool, tool_label(agent, tool), status=status, elapsed_ms=elapsed_ms)


def read_flow(trace_id: str) -> list[dict]:
    """흐름도(추적 보기)용: 진행 중·24시간 안이면 progress/, 지났으면 flow/ 보관본에서 전부 읽는다."""
    p = path_for(trace_id)
    if p is None:
        return []
    if not p.exists():
        p = flow_dir() / p.name
    return _read_path(p, 0)


def read(trace_id: str, after: int = 0) -> list[dict]:
    """after번째 줄 이후의 이벤트. 없는 trace면 []. 쓰는 중인 마지막 줄이 깨졌으면 건너뛴다(다음 조회에서 읽힘)."""
    return _read_path(path_for(trace_id), after)


def _read_path(p: Path | None, after: int) -> list[dict]:
    if p is None or not p.exists():
        return []
    out = []
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for i, line in enumerate(lines[after:], start=after):
        try:
            out.append({"seq": i + 1, **json.loads(line)})
        except json.JSONDecodeError:
            break
    return out
