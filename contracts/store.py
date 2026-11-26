"""공유 저장소 (result-store-spec 확장, AGENT_DESIGN.md 7장).

| 종류 | 위치 (로컬 백엔드) | 쓰는 쪽 |
| result | {SHARED}/results/{날짜}/{id}.parquet | DB |
| analysis | {SHARED}/analysis/{날짜}/{id}.json | 분석 |
| chart | {SHARED}/charts/{날짜}/{id}.json | 분석 |
| code | {SHARED}/artifacts/{날짜}/{id}/ | codegen |

- ID: {trace_id}-{r|a|c|g}{난수6} → 접두어로 요청 추적, 종류 식별
- 쓰기: 임시 파일 → 원자적 교체 / 읽기: ID만으로 찾는다
- 만든 사람 기록과 읽기 권한 (R1): <id>.meta.json, 모든 읽기에서 check_read
- **저장 백엔드 (R4, docs/roadmap_plan.md)**: 저장 위치는 백엔드가 정한다. 설정 STORE_BACKEND=local(기본)|s3.
  agent는 파일 경로를 직접 다루지 않고 이 모듈의 공개 함수만 쓴다. 파일이 꼭 필요한 곳(분석 계산 프로세스, 코드 빌드 결과 보기)은
  local_path / artifact_dir — 로컬이면 실제 경로, S3면 내려받은 캐시 경로(C1에서 구현).
  응답의 산출물에는 위치(uri: file://… / s3://…)·형식·행 수·크기를 함께 싣는다 (describe / make_artifact).
"""
import json
import os
import secrets
import shutil
import time
from datetime import date
from pathlib import Path
from typing import Protocol

import pandas as pd

from contracts.analysis_schema import AnalysisRecord
from contracts.config import get_settings

SMALL_RESULT_ROWS = 50  # 이하면 응답에 직접 담는다
SAMPLE_ROWS = 3
TTL_DAYS = {"results": 1, "analysis": 7, "artifacts": 30, "charts": 7}
_PREFIX = {"result": "r", "analysis": "a", "code": "c", "chart": "g"}
_DIR = {"result": "results", "analysis": "analysis", "code": "artifacts", "chart": "charts"}
_EXT = {"result": ".parquet", "analysis": ".json", "chart": ".json", "code": ""}
FORMAT = {"result": "parquet", "analysis": "json", "chart": "json", "code": "dir"}
CHART_MAX_POINTS = 500


class StoreError(Exception):
    pass


class StoreAccessError(StoreError):
    """산출물을 볼 권한이 없다 (R1). StoreError의 하위라 기존 '못 찾음' 처리에도 걸리지만, 권한 문제는 따로 잡아 not_allowed로."""


# ---------------- 저장 백엔드 (R4) ----------------
class Backend(Protocol):
    """저장 위치를 감춘다. 이름(name)은 '<id><확장자>' 또는 '<id>.meta.json', 코드 산출물은 '<id>'(폴더)."""

    def put_file(self, kind: str, name: str, src: Path) -> None: ...      # src를 최종 위치로 옮긴다(원자적)
    def put_dir(self, kind: str, name: str, src_dir: Path) -> None: ...   # 폴더째
    def new_tmp_dir(self, kind: str, name: str) -> Path: ...              # 쓰기용 로컬 임시 폴더
    def local_path(self, kind: str, name: str) -> Path: ...               # 읽기용 로컬 경로 (없으면 StoreError)
    def exists(self, kind: str, name: str) -> bool: ...
    def uri(self, kind: str, name: str) -> str: ...
    def size(self, kind: str, name: str) -> int: ...
    def cleanup(self, now: float) -> int: ...


class LocalBackend:
    """서버 폴더 {SHARED}/<종류>/<날짜>/ — 데모·개발용. 날짜 폴더째 TTL로 정리."""

    def _base(self, kind: str) -> Path:
        return get_settings().shared_dir / _DIR[kind]

    def _today(self, kind: str) -> Path:
        d = self._base(kind) / date.today().isoformat()
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _find(self, kind: str, name: str) -> Path:
        base = self._base(kind)
        if base.exists():
            for day in sorted(base.iterdir(), reverse=True):
                p = day / name
                if p.exists():
                    return p
        raise StoreError(f"저장소에서 찾을 수 없습니다: {name} (만료되었거나 잘못된 ID)")

    def new_tmp_dir(self, kind: str, name: str) -> Path:
        tmp = self._today(kind) / f".{name}.{secrets.token_hex(3)}.tmp"
        tmp.mkdir(parents=True)
        return tmp

    def put_file(self, kind: str, name: str, src: Path) -> None:
        os.replace(src, self._today(kind) / name)

    def put_dir(self, kind: str, name: str, src_dir: Path) -> None:
        final = self._today(kind) / name
        if src_dir.parent != final.parent:
            shutil.move(str(src_dir), str(final))
        else:
            os.replace(src_dir, final)

    def local_path(self, kind: str, name: str) -> Path:
        return self._find(kind, name)

    def exists(self, kind: str, name: str) -> bool:
        try:
            self._find(kind, name)
            return True
        except StoreError:
            return False

    def uri(self, kind: str, name: str) -> str:
        return self._find(kind, name).resolve().as_uri()

    def size(self, kind: str, name: str) -> int:
        p = self._find(kind, name)
        return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.is_dir() else p.stat().st_size

    def cleanup(self, now: float) -> int:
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


class S3Backend:
    """S3 백엔드 — 틀만 있다. 구현은 C1 (docs/roadmap_plan.md, docs/data_storage_design.md 1절).
    경로 규칙: s3://<버킷>/<접두어>/<종류>/<부서>/<사용자>/<trace_id>/<이름>  (부서·사용자는 메타의 만든 사람)
    - 수명: S3 수명 주기 규칙(종류별 경로) → cleanup은 아무것도 하지 않는다
    - local_path: 내려받아 로컬 캐시 경로를 돌려준다 (분석 계산 프로세스·빌드 결과 보기용)
    설정: STORE_S3_BUCKET, STORE_S3_PREFIX, (사내 S3 호환이면) STORE_S3_ENDPOINT"""

    def __init__(self) -> None:
        self.bucket = os.environ.get("STORE_S3_BUCKET", "")
        self.prefix = os.environ.get("STORE_S3_PREFIX", "fab-agents").strip("/")
        if not self.bucket:
            raise StoreError("STORE_BACKEND=s3인데 STORE_S3_BUCKET이 없습니다.")

    def key(self, kind: str, name: str, dept: str = "_none", user: str = "_none", trace_id: str = "_none") -> str:
        return f"{self.prefix}/{_DIR[kind]}/{dept}/{user}/{trace_id}/{name}"

    def _todo(self, *_a, **_k):
        raise NotImplementedError("S3 저장은 아직 구현되지 않았다 (로드맵 C1). STORE_BACKEND=local을 쓸 것.")

    put_file = put_dir = new_tmp_dir = local_path = exists = uri = size = _todo

    def cleanup(self, now: float) -> int:
        return 0  # S3 수명 주기 규칙이 담당


_backend_cache: dict[str, Backend] = {}


def backend() -> Backend:
    name = os.environ.get("STORE_BACKEND", "local").lower()
    if name not in _backend_cache:
        _backend_cache[name] = S3Backend() if name == "s3" else LocalBackend()
    return _backend_cache[name]


def _name(kind: str, obj_id: str) -> str:
    return obj_id + _EXT[kind]


def _write_text(kind: str, name: str, text: str) -> None:
    tmp = backend().new_tmp_dir(kind, name) / name
    tmp.write_text(text, encoding="utf-8")
    backend().put_file(kind, name, tmp)
    shutil.rmtree(tmp.parent, ignore_errors=True)


# ---------------- 만든 사람 기록 · 읽기 권한 (R1) ----------------
def _meta_name(obj_id: str) -> str:
    return f"{obj_id}.meta.json"


def _write_meta(obj_id: str, kind: str) -> None:
    """산출물 옆에 만든 사용자·부서를 남긴다. 사용자 없는 요청(평가·개발 스크립트)은 user_id=None."""
    from contracts.context import _trace_id, get_user

    user = get_user()
    meta = {"id": obj_id, "kind": kind, "user_id": getattr(user, "user_id", None), "dept": getattr(user, "dept", None),
            "trace_id": _trace_id.get(), "created_at": round(time.time(), 3)}
    _write_text(kind, _meta_name(obj_id), json.dumps(meta, ensure_ascii=False))


def owner(obj_id: str, kind: str | None = None) -> dict | None:
    """산출물의 만든 사람 기록. 없으면 None (R1 이전 산출물, mock 고정 데이터)."""
    try:
        p = backend().local_path(kind or kind_of(obj_id), _meta_name(obj_id))
        return json.loads(p.read_text(encoding="utf-8"))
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


def _readable(kind: str, obj_id: str) -> Path:
    """찾기 + 권한 확인 → 로컬 경로. 없으면 StoreError, 권한 없으면 StoreAccessError."""
    path = backend().local_path(kind, _name(kind, obj_id))
    check_read(obj_id, kind)
    return path


def new_id(trace_id: str, kind: str) -> str:
    return f"{trace_id}-{_PREFIX[kind]}{secrets.token_hex(3)}"


def kind_of(obj_id: str) -> str:
    tail = obj_id.rsplit("-", 1)[-1]
    for kind, p in _PREFIX.items():
        if tail.startswith(p):
            return kind
    raise StoreError(f"알 수 없는 ID 형식: {obj_id}")


# ---------------- 위치 정보 (R4) ----------------
def exists(obj_id: str) -> bool:
    """있고, 현재 사용자가 읽을 수 있으면 True."""
    try:
        _readable(kind_of(obj_id), obj_id)
        return True
    except StoreError:
        return False


def describe(obj_id: str, rows: int | None = None) -> dict:
    """산출물의 위치·형식·크기 {uri, format, rows, bytes}. 응답 계약(Artifact)에 싣는다. 못 찾으면 빈 값."""
    kind = kind_of(obj_id)
    name = _name(kind, obj_id)
    try:
        return {"uri": backend().uri(kind, name), "format": FORMAT[kind], "rows": rows, "bytes": backend().size(kind, name)}
    except (StoreError, OSError, NotImplementedError):
        return {"uri": None, "format": FORMAT[kind], "rows": rows, "bytes": None}


def make_artifact(kind: str, obj_id: str, summary: str, rows: int | None = None):
    """위치 정보를 채운 Artifact (R4). agent는 Artifact(kind, id, summary) 대신 이걸 쓴다."""
    from contracts.schemas import Artifact

    return Artifact(kind=kind, id=obj_id, summary=summary, **describe(obj_id, rows))


# ---------------- result (DataFrame) ----------------
def save_result(trace_id: str, df: pd.DataFrame, result_id: str | None = None) -> str:
    """result_id는 mock 고정 데이터용. 일반적으로는 생략."""
    rid = result_id or new_id(trace_id, "result")
    name = _name("result", rid)
    tmp = backend().new_tmp_dir("result", name) / name  # 동시 쓰기 충돌 방지 (요청마다 다른 임시 폴더)
    df.to_parquet(tmp, compression="snappy", index=False)
    backend().put_file("result", name, tmp)
    shutil.rmtree(tmp.parent, ignore_errors=True)
    _write_meta(rid, "result")
    return rid


def load_result(result_id: str) -> pd.DataFrame:
    return pd.read_parquet(_readable("result", result_id))


def local_path(result_id: str) -> Path:
    """결과 표의 로컬 파일 경로 — 다른 프로세스(분석 계산)에 넘길 때만 쓴다. S3 백엔드면 내려받은 캐시 경로."""
    return _readable("result", result_id)


def summarize(df: pd.DataFrame, n: int = SAMPLE_ROWS) -> str:
    """응답에 넣을 요약: 건수, 컬럼, 샘플 n행."""
    head = df.head(n).to_csv(index=False).strip()
    return f"{len(df)}행, 컬럼: {', '.join(map(str, df.columns))}\n샘플:\n{head}"


# ---------------- analysis (JSON) ----------------
def save_analysis(record: AnalysisRecord) -> str:
    _write_text("analysis", _name("analysis", record.analysis_id), record.model_dump_json(by_alias=True, indent=2))
    _write_meta(record.analysis_id, "analysis")
    return record.analysis_id


def load_analysis(analysis_id: str) -> AnalysisRecord:
    return AnalysisRecord.model_validate(json.loads(_readable("analysis", analysis_id).read_text(encoding="utf-8")))


# ---------------- chart (JSON 사양 + 데이터) ----------------
def save_chart(trace_id: str, spec: dict) -> str:
    """spec: {type, title, x, y:[...], unit, rows:[{...}]} — 화면이 그대로 그린다(값은 코드가 데이터에서 뽑은 것)."""
    cid = new_id(trace_id, "chart")
    _write_text("chart", _name("chart", cid), json.dumps({"chart_id": cid, **spec}, ensure_ascii=False, default=str))
    _write_meta(cid, "chart")
    return cid


def load_chart(chart_id: str) -> dict:
    return json.loads(_readable("chart", chart_id).read_text(encoding="utf-8"))


# ---------------- code artifact (folder) ----------------
def new_artifact_dir(trace_id: str) -> tuple[str, Path]:
    """쓰기용 임시 폴더. 다 쓴 뒤 commit_artifact로 확정."""
    aid = new_id(trace_id, "code")
    return aid, backend().new_tmp_dir("code", aid)


def commit_artifact(artifact_id: str, tmp_dir: Path) -> Path:
    backend().put_dir("code", artifact_id, tmp_dir)
    _write_meta(artifact_id, "code")
    return backend().local_path("code", artifact_id)


def artifact_dir(artifact_id: str) -> Path:
    """코드 산출물 폴더의 로컬 경로 (보기·채점용). S3 백엔드면 내려받은 캐시 경로."""
    return _readable("code", artifact_id)


# ---------------- 정리 ----------------
def cleanup(now: float | None = None) -> int:
    """보관 기간 지난 산출물 삭제. 반환: 삭제한 묶음 수 (로컬은 날짜 폴더, S3는 수명 주기 규칙이 담당해 0)."""
    return backend().cleanup(now or time.time())
