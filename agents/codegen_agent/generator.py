"""⑤ 코드 채우기 (plan.md 3.6) — LLM 1회(+수정 시 1회씩). 고정 템플릿의 '로직 빈칸'만 채운다.

사실 빈칸(설비·챔버·센서·임계치·클래스 이름)은 코드가 채우고 LLM은 바꿀 수 없다.
참고 예시는 사내 예시 코드(mock_data/rag_code)에서 모듈 종류에 맞는 것을 고른다.
"""
from pydantic import BaseModel, Field

from agents.codegen_agent.facts import Facts
from agents.codegen_agent.headergen import const_name
from agents.codegen_agent.llm import structured
from contracts.config import get_settings

CLASS_NAME = {"fdc_interlock": "FdcInterlock", "spec_monitor": "SpecMonitor"}
EXAMPLES = {
    "fdc_interlock": ["cmp_pad_temp_interlock.hpp", "consecutive_judge.hpp"],
    "spec_monitor": ["cvd_spec_checker.cpp"],
}


class LogicSlots(BaseModel):
    """템플릿 빈칸 중 LLM이 채우는 부분."""
    class_doc: str = Field(description="클래스 설명 한 줄 (줄바꿈 없이)")
    ctor_validation: str = Field(description="생성자 본문에 들어갈 추가 검증 코드 (없으면 빈 문자열)")
    evaluate_body: str = Field(description="evaluate()의 본문. 대상 필터 뒤에 실행된다. 반드시 Verdict를 return")
    extra_config: str = Field(default="", description="Config 구조체에 추가할 멤버 (없으면 빈 문자열)")
    extra_members: str = Field(default="", description="클래스에 추가할 private 멤버 (없으면 빈 문자열)")
    test_cases: str = Field(description="GoogleTest TEST(...) 블록들")


def fixed_slots(f: Facts) -> dict[str, str]:
    """코드가 사실로 채우는 빈칸. LLM 출력과 섞이지 않는다."""
    t = f.thresholds
    sensor = f.sensors[0].sensor_id if f.kind == "fdc_interlock" else "*"
    if f.kind == "fdc_interlock":
        purpose = f"{f.eqp_id} {f.chamber} {sensor} {t.stat} 기준 WARN {t.warn} / HOLD {t.hold} (최근 {t.window}장 중 {t.min_hits}장)"
    else:
        purpose = f"{f.eqp_id} {f.chamber} {f.step_id} 센서 {len(f.sensors)}종의 레시피 스펙(LSL/USL) 이탈 감시"
    return {
        "CLASS_NAME": CLASS_NAME[f.kind], "EQP_ID": f.eqp_id, "CHAMBER": f.chamber, "SENSOR_ID": sensor,
        "STEP_ID": f.step_id, "WARN": repr(float(t.warn or 0.0)), "HOLD": repr(float(t.hold or 0.0)),
        "ANALYSIS_ID": f.analysis_id or "user-specified", "PURPOSE": purpose,
    }


def _examples(kind: str) -> str:
    base = get_settings().mock_data_dir / "rag_code"
    return "\n\n".join(f"// ===== 사내 예시: {n} =====\n" + (base / n).read_text(encoding="utf-8") for n in EXAMPLES[kind])


def _templates() -> str:
    base = get_settings().mock_data_dir / "codegen_templates"
    names = ["interlock.hpp.tmpl", "interlock.cpp.tmpl", "test.cpp.tmpl"]
    return "\n\n".join(f"// ===== 템플릿: {n} =====\n" + (base / n).read_text(encoding="utf-8") for n in names)


def _facts_block(f: Facts) -> str:
    t = f.thresholds
    lines = [f"- 모듈 종류: {f.kind} (클래스 이름 {CLASS_NAME[f.kind]} — 고정)",
             f"- 대상: 공정 {f.step_id} / 설비 {f.eqp_id} / 챔버 {f.chamber} (같은 설비의 챔버: {', '.join(f.all_chambers)})"]
    others = [c for c in f.all_chambers if c != f.chamber]
    lines.append(f"- '대상 아닌 챔버 SKIP' 테스트에는 {others[0]}를 쓴다." if others else
                 "- 이 설비는 챔버가 하나뿐이다. '대상 아닌 챔버 SKIP' 테스트에는 실제 없는 챔버 이름(CH-B 등)을 지어내지 말고 "
                 "\"UNKNOWN_CHAMBER\"를 쓴다.")  # B31
    if f.kind == "fdc_interlock":
        s = f.sensors[0]
        lines += [f"- 센서: {s.sensor_id} ({s.unit}), 상수 fab::sensors::{const_name(s.sensor_id)}, 레시피 스펙 {s.lsl}~{s.usl}",
                  f"- 판정 값: SensorSummary의 {t.stat}_val",
                  f"- 임계치: cfg_.warn = {t.warn}, cfg_.hold = {t.hold}, HOLD는 최근 cfg_.window({t.window})장 중 "
                  f"cfg_.min_hits({t.min_hits})장이 hold 이상일 때 (judge_ 사용). 출처: {t.source}"]
    else:
        lines.append("- 감시 센서와 스펙 (sensors.generated.hpp 상수로 참조):")
        lines += [f"  - {s.sensor_id} ({s.unit}): fab::sensors::{const_name(s.sensor_id)}, LSL {s.lsl}, USL {s.usl}" for s in f.sensors]
        lines.append("- 판정: 센서의 mean_val이 그 센서 스펙의 lsl 미만 또는 usl 초과면 WARN, 아니면 OK. HOLD는 쓰지 않는다.")
        lines.append("  cfg_.sensor_id는 \"*\"(전부)다. s.sensor_id로 어느 센서인지 찾아 그 센서의 스펙과 비교한다. "
                     "목록에 없는 센서는 SKIP.")
    return "\n".join(lines)


GENERATOR_PROMPT = """\
너는 반도체 설비용 C++17 코드를 쓴다. 아래 고정 템플릿의 빈칸 중 **로직 빈칸만** 채운다.
템플릿의 다른 부분(파일 구조, 클래스 이름, Config의 고정 멤버, 대상 필터, CMake, 재생 main)은 바꾸지 않는다.

# 사실 (코드가 실제 데이터에서 확인한 값 — 이것만 쓴다)
{facts}

# 규칙 (코드가 검사한다)
- evaluate_body: 임계치·기준은 cfg_.warn / cfg_.hold / cfg_.window / cfg_.min_hits 또는 fab::sensors 상수로만 쓴다.
  숫자 리터럴(0, 1 제외)이나 설비·챔버·센서 이름 문자열을 로직에 직접 쓰지 않는다.
- 쓸 수 있는 것: SensorSummary(wafer_id, step_id, eqp_id, chamber, sensor_id, mean_val, max_val, std_val), Verdict(kOk, kWarn, kHold, kSkip),
  judge_(ConsecutiveJudge: push(bool) → 연속 조건 충족 여부), cfg_, fab::sensors 네임스페이스 상수, <cmath>·<string>·<vector>·<array>.
- 금지: 외부 프로세스, 네트워크, 파일 쓰기, raw new/delete, 설비 쓰기 함수, 무한 루프, 템플릿에 없는 #include.
- test_cases: TEST(...) 블록 4~6개. base_config()와 make(eqp, chamber, sensor, value)를 써라.
  최소: 정상 OK / WARN 경계 / (fdc_interlock이면) HOLD 연속 조건 / 대상이 아닌 챔버 SKIP / 잘못된 설정이면 예외.
  테스트에 쓰는 이름은 사실에 있는 설비·챔버·센서만. 경계값 테스트 숫자는 사실의 임계치·스펙을 쓴다.
- -Wall -Wextra -Werror로 빌드된다: 안 쓰는 변수, 부호 비교 경고가 없게.
- class_doc은 한 줄.

# 이 요청의 sensors.generated.hpp (코드가 DB 메타로 생성 — 멤버 이름은 여기 적힌 것만 있다)
{header}
※ sensor_id 등은 std::string_view다. make()나 std::string 비교에 넘길 때는 std::string(fab::sensors::kXxx.sensor_id)로 감싼다.

# 템플릿
{templates}

# 사내 예시 코드 (구조 참고용 — 그대로 복사하지 말 것)
{examples}
"""


def generate(f: Facts, previous_errors: list[str], header: str = "", model=None) -> LogicSlots:
    user = "위 사실로 로직 빈칸을 채워라."
    if previous_errors:
        user += "\n\n이전 시도가 실패했다. 아래 오류를 모두 고쳐라 (같은 코드를 다시 내지 말 것):\n" + "\n\n".join(previous_errors[-2:])
    system = GENERATOR_PROMPT.format(facts=_facts_block(f), header=header or "(없음)", templates=_templates(),
                                     examples=_examples(f.kind))
    return structured(LogicSlots, system, user, model=model)


def to_slots(logic: LogicSlots) -> dict[str, str]:
    return {"CLASS_DOC": logic.class_doc, "CTOR_VALIDATION": logic.ctor_validation, "EVALUATE_BODY": logic.evaluate_body,
            "EXTRA_CONFIG": logic.extra_config, "EXTRA_MEMBERS": logic.extra_members, "TEST_CASES": logic.test_cases}
