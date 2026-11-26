"""지식 파일(yaml 2개) 로드·캐시·DB 대조 (plan.md 3.1).

원본 규칙: 스키마·용어 지식의 원본은 yaml. 실행 시 읽어 프롬프트 입력으로 넣고, 프롬프트 문자열에 복사하지 않는다.
"""
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import yaml

from agents.db_agent.settings import get_db_settings
from contracts.config import get_settings


@dataclass(frozen=True)
class ColumnInfo:
    name: str
    desc: str
    probe: str  # "true" | "search" | "false"
    kind: str  # "" | "datetime"
    sensitive: bool


@dataclass
class Knowledge:
    ontology: dict
    schema: dict
    ontology_text: str
    schema_text: str

    # ---------- 조회 ----------
    def tables(self) -> list[str]:
        return list(self.schema["tables"].keys())

    def allowed_tables(self) -> set[str]:
        """조회 가능한 테이블. forbidden 등급은 빠진다 (R2)."""
        override = get_db_settings().allowed_tables
        base = set(override) if override else set(self.tables())
        return {t for t in base if self.tier(t) != "forbidden"}

    def table_desc(self, table: str) -> str:
        return self.schema["tables"][table]["desc"]

    def column(self, table: str, column: str) -> ColumnInfo | None:
        c = self.schema["tables"].get(table, {}).get("columns", {}).get(column)
        if c is None:
            return None
        probe = c.get("probe", False)
        probe = "search" if probe == "search" else ("true" if probe is True else "false")
        return ColumnInfo(column, c.get("desc", ""), probe, c.get("kind", ""), bool(c.get("sensitive", False)))

    def columns(self, table: str) -> list[ColumnInfo]:
        return [self.column(table, c) for c in self.schema["tables"][table]["columns"]]

    def tier(self, table: str) -> str:
        """테이블 등급 (R2): summary(기본) / raw / forbidden."""
        return str(self.schema["tables"].get(table, {}).get("tier", "summary"))

    def raw_scopes(self) -> dict[str, dict]:
        """raw 테이블 → 범위 규칙 {any_of, time_column, max_days, hint}."""
        return {t: dict(v.get("scope") or {}) for t, v in self.schema["tables"].items() if v.get("tier") == "raw"}

    def sensitive_columns(self) -> set[str]:
        return {c.name for t in self.tables() for c in self.columns(t) if c.sensitive}

    def templates(self) -> dict[str, str]:
        return self.ontology.get("query_templates", {})

    def data_period(self) -> tuple[str, str]:
        p = self.ontology.get("data_period", {})
        return p.get("from", ""), p.get("to", "")

    def prompt_block(self) -> str:
        """프롬프트에 넣을 지식 블록 (파일 원문 그대로)."""
        return (
            "<fab_ontology.yaml>\n" + self.ontology_text.strip() + "\n</fab_ontology.yaml>\n\n"
            "<fab_schema.yaml>\n" + self.schema_text.strip() + "\n</fab_schema.yaml>"
        )

    # ---------- 데이터 반영 시각 (T1) ----------
    def freshness_source(self, table: str) -> tuple[str, str] | None:
        """(시각을 볼 테이블, 컬럼). freshness_from이면 그 테이블을 따라간다(한 단계)."""
        t = self.schema["tables"].get(table) or {}
        if t.get("freshness_column"):
            return table, t["freshness_column"]
        src = t.get("freshness_from")
        if src and (self.schema["tables"].get(src) or {}).get("freshness_column"):
            return src, self.schema["tables"][src]["freshness_column"]
        return None

    def latest(self, db_path: Path, table: str) -> str | None:
        """그 테이블 데이터의 최신 반영 시각('YYYY-MM-DD HH:MM'). DB 파일이 바뀌면 다시 계산."""
        src = self.freshness_source(table)
        if src is None:
            return None
        try:
            key = (str(db_path), db_path.stat().st_mtime, *src)
        except OSError:
            return None
        if key not in _latest_cache:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                v = con.execute(f'SELECT MAX("{src[1]}") FROM "{src[0]}"').fetchone()[0]
            except sqlite3.Error:
                v = None
            finally:
                con.close()
            _latest_cache[key] = str(v)[:16] if v else None
        return _latest_cache[key]

    # ---------- DB 대조 ----------
    def diff_with_db(self, db_path: Path) -> list[str]:
        """yaml과 실제 DB의 테이블·컬럼 차이. 비어 있으면 일치."""
        problems: list[str] = []
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            db_tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            yml_tables = set(self.tables())
            problems += [f"DB에만 있는 테이블: {t}" for t in sorted(db_tables - yml_tables)]
            problems += [f"yaml에만 있는 테이블: {t}" for t in sorted(yml_tables - db_tables)]
            for t in sorted(db_tables & yml_tables):
                db_cols = {r[1] for r in con.execute(f'PRAGMA table_info("{t}")')}
                yml_cols = set(self.schema["tables"][t]["columns"])
                problems += [f"{t}: DB에만 있는 컬럼 {c}" for c in sorted(db_cols - yml_cols)]
                problems += [f"{t}: yaml에만 있는 컬럼 {c}" for c in sorted(yml_cols - db_cols)]
        finally:
            con.close()
        return problems


_cache: dict[str, tuple[tuple[float, float], Knowledge]] = {}
_latest_cache: dict[tuple, str | None] = {}  # (db 경로, 수정 시각, 테이블, 컬럼) → 최신 시각


def _paths() -> tuple[Path, Path]:
    base = get_settings().mock_data_dir / "ontology"
    return base / "fab_ontology.yaml", base / "fab_schema.yaml"


def get_knowledge() -> Knowledge:
    """파일 수정 시각이 바뀌면 다시 읽는다."""
    onto_p, schema_p = _paths()
    key = str(onto_p.parent)
    mtimes = (onto_p.stat().st_mtime, schema_p.stat().st_mtime)
    cached = _cache.get(key)
    if cached and cached[0] == mtimes:
        return cached[1]
    onto_text = onto_p.read_text(encoding="utf-8")
    schema_text = schema_p.read_text(encoding="utf-8")
    k = Knowledge(yaml.safe_load(onto_text), yaml.safe_load(schema_text), onto_text, schema_text)
    _cache[key] = (mtimes, k)
    return k
