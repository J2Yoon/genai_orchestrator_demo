"""공유 저장소 (result-store-spec 확장, AGENT_DESIGN.md 7장).

| 종류 | 경로 | 쓰는 쪽 |
| result | {SHARED}/results/{날짜}/{id}.parquet | DB |
| analysis | {SHARED}/analysis/{날짜}/{id}.json | 분석 |
| code | {SHARED}/artifacts/{날짜}/{id}/ | codegen |

- ID: {trace_id}-{r|a|c}{난수6} → 접두어로 요청 추적, 종류 식별
- 쓰기: 임시 파일 → os.replace (원자적)
- 읽기: ID만으로 찾을 수 있다 (날짜 폴더 검색)
"""
import json
import os
import secrets
import shutil
import time
from datetime import date
from pathlib import Path

import pandas as pd

from contracts.analysis_schema import AnalysisRecord
from contracts.config import get_settings

SMALL_RESULT_ROWS = 50  # 이하면 응답에 직접 담는다
SAMPLE_ROWS = 3
TTL_DAYS = {"results": 1, "analysis": 7, "artifacts": 30, "charts": 7}
_PREFIX = {"result": "r", "analysis": "a", "code": "c", "chart": "g"}
_DIR = {"result": "results", "analysis": "analysis", "code": "artifacts", "chart": "charts"}
CHART_MAX_POINTS = 500


class StoreError(Exception):
    pass


class StoreAccessError(StoreError):
    """산출물을 볼 권한이 없다 (R1). StoreError의 하위라 기존 '못 찾음' 처리에도 걸리지만, 권한 문제는 따로 잡아 not_allowed로."""


# ---------------- 만든 사람 기록 · 읽기 권한 (R1) ----------------
def _meta_name(obj_id: str) -> str:
    return f"{obj_id}.meta.json"


def _write_meta(day_dir: Path, obj_id: str, kind: str) -> None:
    """산출물 옆에 만든 사용자·부서를 남긴다. 사용자 없는 요청(평가·개발 스크립트)은 user_id=None."""
    from contracts.context import _trace_id, get_user

    user = get_user()
    meta = {"id": obj_id, "kind": kind, "user_id": getattr(user, "user_id", None), "dept": getattr(user, "dept", None),
            "trace_id": _trace_id.get(), "created_at": round(time.time(), 3)}
    final = day_dir / _meta_name(obj_id)
    tmp = final.with_suffix(f".{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, final)


def owner(obj_id: str, kind: str | None = None) -> dict | None:
    """산출물의 만든 사람 기록. 없으면 None (R1 이전 산출물, mock 고정 데이터)."""
    try:
        return json.loads(_find(kind or kind_of(obj_id), _meta_name(obj_id)).read_text(encoding="utf-8"))
    except (StoreError, OSError, json.JSONDecodeError):
        return None


def check_read(obj_id: str, kind: str | None = None, user=None, *, use_context: bool = True) -> None:
    """읽기 권한 확인. 거부면 StoreAccessError + 감사 로그. user를 안 주면 현재 요청의 사용자(contextvars)."""
    from contracts.context import get_user
    from contracts.tool_hooks import audit, can_read_artifact

    kind = kind or kind_of(obj_id)
    if user is None and use_context:
        user = get_user()
    d = can_read_artifact(user, owner(obj_id, kind), kind)
    if not d.allowed:
        audit({"agent": "store", "tool": "read_artifact", "args": {"id": obj_id}, "user_id": getattr(user, "user_id", None),
               "dept": getattr(user, "dept", None), "decision": "deny", "rule": d.rule, "reason": d.reason})
        raise StoreAccessError(d.reason)


def new_id(trace_id: str, kind: str) -> str:
    return f"{trace_id}-{_PREFIX[kind]}{secrets.token_hex(3)}"


def kind_of(obj_id: str) -> str:
    tail = obj_id.rsplit("-", 1)[-1]
    for kind, p in _PREFIX.items():
        if tail.startswith(p):
            return kind
    raise StoreError(f"알 수 없는 ID 형식: {obj_id}")


def _base(kind: str) -> Path:
    return get_settings().shared_dir / _DIR[kind]


def _today_dir(kind: str) -> Path:
    d = _base(kind) / date.today().isoformat()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _find(kind: str, name: str) -> Path:
    base = _base(kind)
    if base.exists():
        for day in sorted(base.iterdir(), reverse=True):
            p = day / name
            if p.exists():
                return p
    raise StoreError(f"저장소에서 찾을 수 없습니다: {name} (만료되었거나 잘못된 ID)")


# ---------------- result (DataFrame) ----------------
def save_result(trace_id: str, df: pd.DataFrame, result_id: str | None = None) -> str:
    """result_id는 mock 고정 데이터용. 일반적으로는 생략."""
    rid = result_id or new_id(trace_id, "result")
    final = _today_dir("result") / f"{rid}.parquet"
    tmp = final.with_suffix(f".{secrets.token_hex(4)}.tmp")  # 동시 쓰기 충돌 방지
    df.to_parquet(tmp, compression="snappy", index=False)
    os.replace(tmp, final)
    _write_meta(final.parent, rid, "result")
    return rid


def load_result(result_id: str) -> pd.DataFrame:
    path = _find("result", f"{result_id}.parquet")
    check_read(result_id, "result")
    return pd.read_parquet(path)


def result_path(result_id: str) -> Path:
    path = _find("result", f"{result_id}.parquet")
    check_read(result_id, "result")
    return path


def summarize(df: pd.DataFrame, n: int = SAMPLE_ROWS) -> str:
    """응답에 넣을 요약: 건수, 컬럼, 샘플 n행."""
    head = df.head(n).to_csv(index=False).strip()
    return f"{len(df)}행, 컬럼: {', '.join(map(str, df.columns))}\n샘플:\n{head}"


# ---------------- analysis (JSON) ----------------
def save_analysis(record: AnalysisRecord) -> str:
    final = _today_dir("analysis") / f"{record.analysis_id}.json"
    tmp = final.with_suffix(f".{secrets.token_hex(4)}.tmp")
    tmp.write_text(record.model_dump_json(by_alias=True, indent=2), encoding="utf-8")
    os.replace(tmp, final)
    _write_meta(final.parent, record.analysis_id, "analysis")
    return record.analysis_id


def load_analysis(analysis_id: str) -> AnalysisRecord:
    path = _find("analysis", f"{analysis_id}.json")
    check_read(analysis_id, "analysis")
    return AnalysisRecord.model_validate(json.loads(path.read_text(encoding="utf-8")))


# ---------------- chart (JSON 사양 + 데이터) ----------------
def save_chart(trace_id: str, spec: dict) -> str:
    """spec: {type, title, x, y:[...], unit, rows:[{...}]} — 화면이 그대로 그린다(값은 코드가 데이터에서 뽑은 것)."""
    cid = new_id(trace_id, "chart")
    final = _today_dir("chart") / f"{cid}.json"
    tmp = final.with_suffix(f".{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps({"chart_id": cid, **spec}, ensure_ascii=False, default=str), encoding="utf-8")
    os.replace(tmp, final)
    _write_meta(final.parent, cid, "chart")
    return cid


def load_chart(chart_id: str) -> dict:
    path = _find("chart", f"{chart_id}.json")
    check_read(chart_id, "chart")
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------- code artifact (folder) ----------------
def new_artifact_dir(trace_id: str) -> tuple[str, Path]:
    """임시 폴더를 만들어 돌려준다. 다 쓴 뒤 commit_artifact로 확정."""
    aid = new_id(trace_id, "code")
    tmp = _today_dir("code") / f".{aid}.tmp"
    tmp.mkdir(parents=True)
    return aid, tmp


def commit_artifact(artifact_id: str, tmp_dir: Path) -> Path:
    final = tmp_dir.parent / artifact_id
    os.replace(tmp_dir, final)
    _write_meta(final.parent, artifact_id, "code")
    return final


def artifact_dir(artifact_id: str) -> Path:
    path = _find("code", artifact_id)
    check_read(artifact_id, "code")
    return path


# ---------------- 정리 ----------------
def cleanup(now: float | None = None) -> int:
    """TTL 지난 날짜 폴더 삭제. 삭제한 폴더 수 반환."""
    now = now or time.time()
    removed = 0
    for kind_dir, days in TTL_DAYS.items():
        base = get_settings().shared_dir / kind_dir
        if not base.exists():
            continue
        for day in base.iterdir():
            try:
                age_days = (now - time.mktime(date.fromisoformat(day.name).timetuple())) / 86400
            except ValueError:
                continue
            if age_days > days + 1:
                shutil.rmtree(day, ignore_errors=True)
                removed += 1
    return removed
