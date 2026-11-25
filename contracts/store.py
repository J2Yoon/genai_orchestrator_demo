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
    return rid


def load_result(result_id: str) -> pd.DataFrame:
    return pd.read_parquet(_find("result", f"{result_id}.parquet"))


def result_path(result_id: str) -> Path:
    return _find("result", f"{result_id}.parquet")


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
    return record.analysis_id


def load_analysis(analysis_id: str) -> AnalysisRecord:
    raw = json.loads(_find("analysis", f"{analysis_id}.json").read_text(encoding="utf-8"))
    return AnalysisRecord.model_validate(raw)


# ---------------- chart (JSON 사양 + 데이터) ----------------
def save_chart(trace_id: str, spec: dict) -> str:
    """spec: {type, title, x, y:[...], unit, rows:[{...}]} — 화면이 그대로 그린다(값은 코드가 데이터에서 뽑은 것)."""
    cid = new_id(trace_id, "chart")
    final = _today_dir("chart") / f"{cid}.json"
    tmp = final.with_suffix(f".{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps({"chart_id": cid, **spec}, ensure_ascii=False, default=str), encoding="utf-8")
    os.replace(tmp, final)
    return cid


def load_chart(chart_id: str) -> dict:
    return json.loads(_find("chart", f"{chart_id}.json").read_text(encoding="utf-8"))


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
    return final


def artifact_dir(artifact_id: str) -> Path:
    return _find("code", artifact_id)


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
