"""analysis_id JSON 스키마 — 분석 agent가 쓰고 codegen agent가 읽는 계약 (AGENT_DESIGN.md 5.3)."""
from typing import Literal

from pydantic import BaseModel, Field, model_validator

Verdict = Literal["cause_found", "no_effect", "inconclusive"]


class Period(BaseModel):
    from_: str = Field(alias="from")
    to: str

    model_config = {"populate_by_name": True}


class RootCause(BaseModel):
    step: str
    eqp_id: str
    chamber: str
    evidence: str = ""


class Threshold(BaseModel):
    sensor: str
    stat: str = "mean"  # mean / max / std
    unit: str
    warn: float
    hold: float
    window: int = 3
    min_hits: int = 2
    method: str = ""
    recipe_usl: float | None = None

    @model_validator(mode="after")
    def _check(self) -> "Threshold":
        if self.warn > self.hold:
            raise ValueError("warn must be <= hold")
        if self.recipe_usl is not None and self.hold > self.recipe_usl:
            raise ValueError("hold must be <= recipe USL")
        if not 1 <= self.min_hits <= self.window:
            raise ValueError("1 <= min_hits <= window")
        return self


class DefectSignature(BaseModel):
    class_: str = Field(alias="class")
    map_pattern: str = ""
    bin: int | None = None

    model_config = {"populate_by_name": True}


class AnalysisRecord(BaseModel):
    analysis_id: str
    type: str
    period: Period
    root_cause: RootCause | None = None
    thresholds: list[Threshold] = Field(default_factory=list)
    defect_signature: DefectSignature | None = None
    source_result_ids: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    # v1.2 추가 (기본값 있는 선택 필드 — 호환 변경). 구조화돼 있어야 평가를 코드로 채점하고
    # main·codegen이 문장을 해석하지 않아도 된다.
    verdict: Verdict | None = None  # 원인 찾음 / 영향 없음 / 판단 불가
    onset: str | None = None  # 이상 시작 시점 YYYY-MM-DD
    skill: str | None = None  # 사용한 분석 skill
