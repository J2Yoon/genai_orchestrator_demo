"""② 사실 수집 (plan.md 3.3) — LLM이 코드를 쓰기 전에, 코드에 들어갈 사실을 실제 데이터에서 정한다.

- analysis_id → 원인 설비·챔버·공정, 임계치 (분석 결과가 사용자가 적은 숫자보다 우선)
- DB agent → 설비·챔버 존재와 담당 공정, 공정 센서 메타·레시피 스펙, 재생용 웨이퍼 데이터
- 사용자 표현("반사전력") → 실제 센서 ID(RF_REFL_PWR). 못 찾으면 실제 후보와 함께 되묻는다 (센서명 환각 차단)
LLM 없음. 실패는 FactsError(kind, message, missing)로 알린다.
"""
import io
import re
from dataclasses import dataclass, field
from functools import lru_cache

import pandas as pd
import yaml

from agents.codegen_agent import state as st
from agents.codegen_agent.headergen import SensorMeta
from agents.codegen_agent.settings import get_codegen_settings
from contracts import store
from contracts.client import call_agent
from contracts.config import get_settings
from contracts.schemas import AgentResponse
from contracts.tool_hooks import guarded_run

_CSV = re.compile(r"```csv\s*\n(.*?)```", re.S)
# 저수율 판정 기준선 (mock_data/rag_docs/yield_analysis_sop.md: 제품 기준선 대비 -5%p)
PRODUCT_BASELINE = {"D1X-8G": 91.5, "N2Y-512": 89.0}
LOW_YIELD_MARGIN = 5.0


class FactsError(Exception):
    def __init__(self, kind: str, message: str, missing: list[str] | None = None):
        super().__init__(message)
        self.kind, self.message, self.missing = kind, message, missing or []


@dataclass
class Thresholds:
    warn: float | None = None
    hold: float | None = None
    window: int = 3
    min_hits: int = 2
    stat: str = "mean"
    source: str = ""  # "analysis:<id>" | "user" | "recipe_spec"


@dataclass
class Facts:
    kind: str
    eqp_id: str
    chamber: str
    step_id: str
    eqp_type: str
    sensors: list[SensorMeta] = field(default_factory=list)  # 대상 센서 (DB 메타 그대로)
    all_sensors: list[SensorMeta] = field(default_factory=list)  # 그 공정의 전체 센서 (후보 안내·이름 대조용)
    thresholds: Thresholds = field(default_factory=Thresholds)
    analysis_id: str = ""
    all_chambers: list[str] = field(default_factory=list)  # 같은 설비의 챔버 전부 (다른 챔버 SKIP 테스트용)

    def names(self) -> set[str]:
        """코드에 나와도 되는 이름 (정적 검사의 이름 대조 기준)."""
        return {self.eqp_id, self.chamber, self.step_id, self.eqp_type, *self.all_chambers,
                *(s.sensor_id for s in self.all_sensors)}


# ---------------- DB 호출 ----------------
def ask_db(task: str, purpose: str = "") -> AgentResponse:
    """purpose: 화면 진행 표시에 쓸 짧은 설명 (예: '설비 목록 확인'). 지시문 원문은 내부용이라 보이지 않는다 (U2)."""
    s = st.current()
    cfg = get_codegen_settings()
    if s.db_calls >= cfg.db_call_limit:
        raise FactsError("system", f"DB 호출 상한({cfg.db_call_limit}회)을 넘었습니다.")
    s.db_calls += 1
    s.db_tasks.append(task)
    args = {"task": task, **({"purpose": purpose} if purpose else {})}
    ran, out = guarded_run("codegen", "db_call", args, lambda: call_agent("db", task))  # 권한 확인 + 감사 로그
    if not ran:
        raise FactsError("not_allowed", f"[권한 없음] {out}")
    return out


def frame(resp: AgentResponse) -> pd.DataFrame:
    """DB 응답의 표: result 산출물(큰 결과) 또는 ```csv 블록(작은 결과)."""
    if resp.status != "ok":
        kind = resp.error_kind or "system"
        raise FactsError(kind if kind in ("missing_info", "not_allowed") else "system",
                         f"DB 조회 실패: {resp.error}", resp.missing)
    rid = next((a.id for a in resp.artifacts if a.kind == "result"), None) or resp.result_id
    if rid:
        return store.load_result(rid)
    m = _CSV.search(resp.result or "")
    if not m:
        raise FactsError("system", "DB 응답에 표가 없습니다.")
    return pd.read_csv(io.StringIO(m.group(1)))


def _col(df: pd.DataFrame, *names: str) -> str | None:
    lower = {c.lower(): c for c in df.columns}
    return next((lower[n] for n in names if n in lower), None)


# ---------------- 설비 ----------------
def equipment(eqp_id: str, chamber: str | None) -> tuple[str, str, str, list[str]]:
    """(chamber, step_id, eqp_type, 그 설비의 챔버 전부). 설비·챔버가 없으면 후보와 함께 missing_info."""
    df = frame(ask_db("equipment 테이블에서 모든 설비의 eqp_id, chamber, eqp_type, step_id 목록 조회 (전체 기간 무관, 마스터 데이터)",
                      purpose="설비 목록 확인"))
    e, c, t, p = (_col(df, "eqp_id"), _col(df, "chamber"), _col(df, "eqp_type"), _col(df, "step_id"))
    if not all((e, c, t, p)):
        raise FactsError("system", f"설비 목록 형식이 예상과 다릅니다: {list(df.columns)}")
    rows = df[df[e] == eqp_id]
    if rows.empty:
        raise FactsError("missing_info", f"설비 '{eqp_id}'는 DB에 없습니다. 설비 후보: {', '.join(sorted(df[e].unique()))}.", ["설비"])
    chambers = sorted(rows[c].unique())
    if chamber is None:
        if len(chambers) > 1:
            raise FactsError("missing_info", f"설비 {eqp_id}의 챔버를 지정해 주세요. 후보: {', '.join(chambers)}.", ["챔버"])
        chamber = chambers[0]
    if chamber not in chambers:
        raise FactsError("missing_info", f"설비 {eqp_id}에는 챔버 '{chamber}'가 없습니다. 후보: {', '.join(chambers)}.", ["챔버"])
    row = rows[rows[c] == chamber].iloc[0]
    return chamber, str(row[p]), str(row[t]), chambers


# ---------------- 센서 ----------------
def sensor_meta(step_id: str, eqp_type: str) -> list[SensorMeta]:
    df = frame(ask_db(f"공정 {step_id}의 센서 메타와 레시피 스펙 조회: sensor_id, unit, target, lsl, usl (템플릿 sensor_meta)",
                      purpose=f"{step_id} 센서·레시피 스펙 확인"))
    sid, unit, tgt, lsl, usl = (_col(df, "sensor_id"), _col(df, "unit"), _col(df, "target"), _col(df, "lsl"), _col(df, "usl"))
    if not all((sid, unit, tgt, lsl, usl)):
        raise FactsError("system", f"센서 메타 형식이 예상과 다릅니다: {list(df.columns)}")
    return [SensorMeta(eqp_type, str(r[sid]), str(r[unit]), float(r[tgt]), float(r[lsl]), float(r[usl]))
            for _, r in df.drop_duplicates(subset=[sid]).iterrows()]


@lru_cache(maxsize=1)
def _aliases() -> dict[str, str]:
    """fab_ontology.yaml의 센서 별칭 → sensor_id (예: 반사전력 → RF_REFL_PWR)."""
    onto = yaml.safe_load((get_settings().mock_data_dir / "ontology" / "fab_ontology.yaml").read_text(encoding="utf-8"))
    out = {}
    for group in onto.get("sensors", {}).values():
        for sid, meta in group.items():
            for a in meta.get("aliases", []):
                out[a.replace(" ", "").lower()] = sid
    return out


def resolve_sensor(term: str, available: list[SensorMeta]) -> SensorMeta:
    ids = {s.sensor_id: s for s in available}
    key = term.strip()
    if key.upper() in ids:
        return ids[key.upper()]
    norm = key.replace(" ", "").lower()
    alias = _aliases().get(norm)
    if alias and alias in ids:
        return ids[alias]
    hit = [s for a, sid in _aliases().items() if (a in norm or norm in a) and sid in ids for s in [ids[sid]]]
    if len({s.sensor_id for s in hit}) == 1:
        return hit[0]
    raise FactsError("missing_info", f"센서 '{term}'는 이 공정에 없습니다. 센서 후보: {', '.join(ids)}.", ["센서"])


# ---------------- 분석 결과 ----------------
def from_analysis(analysis_id: str, sensor_hint: str | None) -> tuple[dict, Thresholds, str | None]:
    """(root_cause dict, 임계치, 센서). 임계치가 없으면 빈 Thresholds."""
    try:
        rec = store.load_analysis(analysis_id)
    except store.StoreAccessError as e:  # 다른 사용자·부서의 분석 결과 (R1)
        raise FactsError("not_allowed", f"[권한 없음] 분석 결과 {analysis_id}를 볼 권한이 없습니다.") from e
    except store.StoreError as e:
        raise FactsError("missing_info", f"분석 결과 {analysis_id}를 찾을 수 없습니다(만료 또는 잘못된 ID). 분석을 다시 요청해 주세요.",
                         ["분석 결과"]) from e
    rc = rec.root_cause.model_dump() if rec.root_cause else {}
    th = next((t for t in rec.thresholds if not sensor_hint or t.sensor == sensor_hint), None) or \
        (rec.thresholds[0] if rec.thresholds else None)
    if th is None:
        return rc, Thresholds(), None
    return rc, Thresholds(th.warn, th.hold, th.window, th.min_hits, th.stat, f"analysis:{analysis_id}"), th.sensor


# ---------------- 재생 데이터 ----------------
def replay_data(f: Facts) -> tuple[pd.DataFrame, pd.DataFrame] | None:
    """대상 센서의 웨이퍼별 요약값(track_in 순) + 불량 라벨. 실패하면 None (재생 없이 진행, 응답에 밝힌다)."""
    if f.kind != "fdc_interlock" or not f.sensors:
        return None
    s = f.sensors[0].sensor_id
    try:
        df = frame(ask_db(
            f"설비 {f.eqp_id} 챔버 {f.chamber} 공정 {f.step_id} 웨이퍼별 FDC 센서 {s}의 mean_val, max_val, std_val와 "
            f"track_in, 제품(product_id), 수율(yield_pct) 조회. 전체 기간, track_in 오름차순, 웨이퍼 1행",
            purpose=f"재생 검증용 과거 센서 데이터 가져오기 ({f.eqp_id} {f.chamber} {s})"))
    except FactsError:
        return None
    need = {c: _col(df, c) for c in ("wafer_id", "mean_val", "max_val", "std_val", "track_in", "product_id", "yield_pct")}
    if not all(need.values()):
        return None
    df = df.rename(columns={v: k for k, v in need.items()}).sort_values("track_in")
    fdc = df.assign(step_id=f.step_id, eqp_id=f.eqp_id, chamber=f.chamber, sensor_id=s)
    base = df["product_id"].map(PRODUCT_BASELINE).fillna(df["yield_pct"].mean())
    labels = pd.DataFrame({"wafer_id": df["wafer_id"], "is_bad": (df["yield_pct"] <= base - LOW_YIELD_MARGIN).astype(int)})
    return fdc, labels
