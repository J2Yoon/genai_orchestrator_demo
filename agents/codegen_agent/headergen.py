"""③ sensors.generated.hpp — DB 센서 메타로 코드가 만든다 (LLM 아님). 생성 코드는 센서명을 문자열로 쓰지 않고 이 상수를 쓴다."""
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class SensorMeta:
    eqp_type: str
    sensor_id: str
    unit: str
    target: float
    lsl: float
    usl: float


def const_name(sensor_id: str) -> str:
    """RF_REFL_PWR → kRfReflPwr"""
    return "k" + "".join(p.capitalize() for p in sensor_id.lower().split("_"))


def chamber_const(eqp_id: str, chamber: str) -> str:
    """ETCH-02, CH-B → kEtch02_ChB"""
    norm = lambda s: "".join(p.capitalize() for p in re.split(r"[^A-Za-z0-9]+", s) if p)  # noqa: E731
    return f"k{norm(eqp_id)}_{norm(chamber)}"


def _num(v: float) -> str:
    return repr(float(v))


def render(sensors: list[SensorMeta], chambers: list[tuple[str, str]], source: str) -> str:
    lines = [
        "// 자동 생성 파일 - 수정 금지. codegen의 코드(LLM 아님)가 DB 센서 메타로 만든다.",
        f"// source: {source}",
        "#pragma once",
        "",
        "#include <string_view>",
        "",
        "namespace fab::sensors {",
        "",
        "struct SensorMeta {",
        "    std::string_view eqp_type;",
        "    std::string_view sensor_id;",
        "    std::string_view unit;",
        "    double target;",
        "    double lsl;",
        "    double usl;",
        "};",
        "",
    ]
    for s in sensors:
        lines.append(f'inline constexpr SensorMeta {const_name(s.sensor_id)}{{"{s.eqp_type}", "{s.sensor_id}", "{s.unit}", '
                     f"{_num(s.target)}, {_num(s.lsl)}, {_num(s.usl)}}};")
    lines.append("")
    lines.append("struct Chamber {")
    lines.append("    std::string_view eqp_id;")
    lines.append("    std::string_view chamber;")
    lines.append("};")
    for e, c in chambers:
        lines.append(f'inline constexpr Chamber {chamber_const(e, c)}{{"{e}", "{c}"}};')
    lines += ["", "}  // namespace fab::sensors", ""]
    return "\n".join(lines)
