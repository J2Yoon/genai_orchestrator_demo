"""분석 결과의 공정·센서·설비·챔버를 실제 ID로 정규화 (Q1: B37·B39, docs/q1_plan.md). LLM 없음.

기준표는 mock_data/ontology/fab_ontology.yaml (공정 ID·별칭, 센서 ID·별칭, 챔버 별칭) — 코드 생성 agent와 같은 원본.
- 이미 ID면 그대로 / 이름·별칭이 한 ID로만 풀리면 바꿈 / 센서 통계 접미어(_mean …)는 떼서 stat으로
- 못 풀리거나 여러 ID로 풀리면 오류(후보와 함께) → save_analysis가 LLM에게 다시 쓰게 돌려보낸다
"""
import re
from functools import lru_cache

import yaml

from contracts.config import get_settings

STAT_SUFFIX = re.compile(r"^(?P<base>.+?)_(?P<stat>mean|avg|average|max|min|std|stdev|median)$", re.I)
_STAT_NAME = {"avg": "mean", "average": "mean", "stdev": "std"}
_EQP = re.compile(r"^\s*([A-Za-z]+)[\s_-]*0*(\d{1,2})\s*$")


def _key(s: str) -> str:
    return re.sub(r"[\s_\-./]", "", str(s or "")).lower()


@lru_cache(maxsize=4)
def _tables(path: str, mtime: float) -> dict[str, dict[str, set[str]]]:
    onto = yaml.safe_load(open(path, encoding="utf-8"))
    out: dict[str, dict[str, set[str]]] = {"step": {}, "sensor": {}, "chamber": {}}

    def add(kind: str, name: str, ident: str) -> None:
        out[kind].setdefault(_key(name), set()).add(ident)

    for sid, v in (onto.get("entities", {}).get("process_step", {}).get("values") or {}).items():
        add("step", sid, sid)
        for a in (v or {}).get("aliases", []):
            add("step", a, sid)
    for group in (onto.get("sensors") or {}).values():
        for sid, v in (group or {}).items():
            add("sensor", sid, sid)
            for a in (v or {}).get("aliases", []):
                add("sensor", a, sid)
    for cid, aliases in (onto.get("entities", {}).get("equipment", {}).get("chamber_aliases") or {}).items():
        add("chamber", cid, cid)
        for a in aliases:
            add("chamber", a, cid)
    return out


def tables() -> dict[str, dict[str, set[str]]]:
    p = get_settings().mock_data_dir / "ontology" / "fab_ontology.yaml"
    return _tables(str(p), p.stat().st_mtime)


def _resolve(kind: str, value: str) -> tuple[str | None, list[str]]:
    """(ID, 후보). ID가 None이면 후보로 오류."""
    hits = tables()[kind].get(_key(value), set())
    if len(hits) == 1:
        return next(iter(hits)), []
    if hits:
        return None, sorted(hits)
    ids = sorted({i for s in tables()[kind].values() for i in s})
    return None, ids[:8]


def normalize_sensor(value: str) -> tuple[str | None, str | None, list[str]]:
    """(센서 ID, 뗀 통계 이름 또는 None, 후보)."""
    ident, cands = _resolve("sensor", value)
    if ident:
        return ident, None, []
    m = STAT_SUFFIX.match(str(value or ""))
    if m:
        base, _ = _resolve("sensor", m["base"])
        if base:
            stat = m["stat"].lower()
            return base, _STAT_NAME.get(stat, stat), []
    return None, None, cands


def normalize_eqp(value: str) -> str:
    """'ETCH02'·'etch-2' → 'ETCH-02' (형식만 맞춘다. 실제로 있는지는 조회 데이터 대조가 본다)."""
    m = _EQP.match(str(value or ""))
    return f"{m[1].upper()}-{int(m[2]):02d}" if m else str(value or "")


def names_for(kind: str, ident: str) -> list[str]:
    """ID와 그 별칭(기준표의 키 형태). 답 본문에 이 중 하나가 있으면 그 ID를 말한 것으로 본다."""
    return [k for k, v in tables()[kind].items() if ident in v]


def sensor_ids() -> set[str]:
    return {i for s in tables()["sensor"].values() for i in s}


def normalize_record(rec) -> tuple[list[str], list[str]]:
    """AnalysisRecord를 제자리에서 고친다. 반환 (바꾼 내역, 오류)."""
    changes, errors = [], []

    def note(before, after):
        if before != after:
            changes.append(f"{before} → {after}")

    if rec.root_cause:
        rc = rec.root_cause
        step, cands = _resolve("step", rc.step)
        if step:
            note(rc.step, step)
            rc.step = step
        else:
            errors.append(f"공정 '{rc.step}'는 공정 ID가 아니다. 후보: {', '.join(cands)}")
        ch, cands = _resolve("chamber", rc.chamber)
        if ch:
            note(rc.chamber, ch)
            rc.chamber = ch
        else:
            errors.append(f"챔버 '{rc.chamber}'는 챔버 ID가 아니다. 후보: {', '.join(cands)}")
        eqp = normalize_eqp(rc.eqp_id)
        note(rc.eqp_id, eqp)
        rc.eqp_id = eqp
        if rc.sensor:  # v1.3 원인 센서 — thresholds와 같은 규칙
            sid, stat, cands = normalize_sensor(rc.sensor)
            if sid:
                note(rc.sensor, sid)
                rc.sensor = sid
                if stat and not rc.stat:
                    rc.stat = stat
            else:
                errors.append(f"센서 '{rc.sensor}'는 센서 ID가 아니다. 후보: {', '.join(cands)}")
    for t in rec.thresholds:
        sid, stat, cands = normalize_sensor(t.sensor)
        if sid:
            note(t.sensor, sid)
            t.sensor = sid
            if stat:
                t.stat = stat
        else:
            errors.append(f"센서 '{t.sensor}'는 센서 ID가 아니다. 후보: {', '.join(cands)}")
    return changes, errors
