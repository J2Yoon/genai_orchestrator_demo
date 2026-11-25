"""① 요구 해석 (plan.md 3.2) — LLM 1회. 사용자 표현을 그대로 뽑기만 하고, 사실 확인·정규화는 facts.py(코드)가 한다."""
from typing import Literal

from pydantic import BaseModel, Field

from agents.codegen_agent.llm import structured


class CodeRequest(BaseModel):
    """설비 코드 생성 요청의 해석."""
    request_type: Literal["generate", "deploy", "modify_recipe", "other"] = Field(
        description="generate=코드 생성, deploy=설비 적용·배포·실행 요청, modify_recipe=레시피·DB 변경 요청, other=코드 생성과 무관")
    kind: Literal["fdc_interlock", "spec_monitor"] = Field(
        description="fdc_interlock=센서 하나를 임계치(WARN/HOLD)로 판정, spec_monitor=여러 센서를 레시피 스펙(LSL/USL)으로 판정")
    eqp_id: str | None = Field(default=None, description="설비 ID (예: ETCH-02). 없으면 null")
    chamber: str | None = Field(default=None, description="챔버를 CH-A/CH-B 형식으로 (B챔버 → CH-B). 없으면 null")
    sensors: list[str] = Field(default_factory=list, description="사용자가 말한 센서 표현 그대로 (예: '반사전력', 'PAD_TEMP')")
    stat: Literal["mean", "max"] = Field(default="mean", description="판정에 쓸 요약값. 지정 없으면 mean")
    warn: float | None = Field(default=None, description="사용자가 숫자로 준 WARN 기준. 없으면 null")
    hold: float | None = Field(default=None, description="사용자가 숫자로 준 HOLD 기준. 없으면 null")
    window: int | None = Field(default=None, description="'최근 N장 중 M장'의 N. 없으면 null")
    min_hits: int | None = Field(default=None, description="'최근 N장 중 M장'의 M. 없으면 null")
    use_analysis: bool = Field(description="분석 결과(analysis_id)를 기준으로 만들라는 요청인가")
    missing: list[str] = Field(default_factory=list,
                               description="추측 없이는 만들 수 없어 빠진 항목. 대상 설비 / 센서 / 모듈 종류 중에서. 없으면 빈 목록")


PARSER_PROMPT = """\
너는 반도체 설비용 C++ 코드 생성 요청을 해석한다. 코드는 쓰지 않는다. 요청을 스키마로만 옮긴다.
- 사용자 표현을 그대로 옮긴다. 센서 이름을 추측해 바꾸지 않는다('반사전력'은 '반사전력' 그대로).
- 숫자 임계치는 사용자가 숫자로 말한 것만 넣는다. 지어내지 않는다.
- 레시피 스펙(LSL/USL)을 벗어나면 알리는 요청은 spec_monitor, 특정 센서의 WARN/HOLD·인터록은 fdc_interlock.
- 설비에 적용·배포·실행해 달라는 요청은 deploy, 레시피·DB 값을 바꿔 달라는 요청은 modify_recipe.
- missing: 대상 설비를 알 수 없고(분석 결과 참조도 없음), 무엇을 감시할지(센서·모듈) 알 수 없을 때만.
  spec_monitor에서 센서를 특정하지 않으면(예: '센서들') 공정 센서 전부라는 뜻이다 — missing이 아니고 sensors는 빈 목록.
  임계치가 없는 것은 missing에 넣지 않는다(분석 결과로 채울 수 있는지는 코드가 판단한다).
분석 결과 참조(refs): {refs}
"""


def parse(task: str, refs: list[str], model=None) -> CodeRequest:
    return structured(CodeRequest, PARSER_PROMPT.format(refs=", ".join(refs) or "없음"), task, model=model)
