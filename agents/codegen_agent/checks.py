"""⑥ 정적 검사 (plan.md 3.7) — LLM이 채운 코드를 컴파일 전에 검사한다. LLM 없음.

1. 금지 패턴 (forbidden_patterns.yaml): 전체 코드 / 로직 빈칸 전용 규칙
2. 이름 대조: 코드에 나온 센서·설비·챔버 이름처럼 생긴 문자열이 사실(Facts)에 있는 것뿐인가
3. 숫자 대조: 테스트·재생 설정에 들어가는 임계치(WARN/HOLD/window/min_hits)는 코드가 사실에서 채운 값 그대로인가
실패 사유는 LLM이 읽고 고칠 수 있는 문장으로 돌려준다.
"""
import re
from dataclasses import dataclass, field
from functools import lru_cache

import yaml

from contracts.config import get_settings

LOGIC_SLOTS = ("EVALUATE_BODY", "CTOR_VALIDATION", "EXTRA_CONFIG", "EXTRA_MEMBERS")
_STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')
_SENSOR_LIKE = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+$")
_EQP_LIKE = re.compile(r"^[A-Z]+-\d{2}$")
_CHAMBER_LIKE = re.compile(r"^CH-[A-Z]$")
_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
_ARRAY_SIZE = re.compile(r"(?<=,)\s*\d+\s*(?=>)|\[\s*\d+\s*\]")
_TEST_PLACEHOLDER = re.compile(r"^(UNKNOWN|NOT_A|DUMMY|FAKE)_")  # 테스트에서 '목록에 없는 센서는 SKIP'을 확인하는 일부러 만든 이름


@dataclass
class CheckResult:
    ok: bool
    problems: list[str] = field(default_factory=list)

    def text(self) -> str:
        return "\n".join(f"- {p}" for p in self.problems)


@lru_cache(maxsize=1)
def _patterns() -> list[dict]:
    spec = yaml.safe_load((get_settings().mock_data_dir / "codegen_templates" / "forbidden_patterns.yaml").read_text(encoding="utf-8"))
    return [dict(p, compiled=re.compile(p["regex"])) for p in spec["patterns"]]


def _strip_comments(code: str) -> str:
    return _COMMENT.sub("", code)


def _num(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def check(slots: dict[str, str], full_files: dict[str, str], allowed_names: set[str],
          fixed_values: dict[str, str]) -> CheckResult:
    """slots: LLM이 채운 빈칸 / full_files: 조립된 전체 파일(공용 헤더 제외) /
    allowed_names: 사실의 이름들 / fixed_values: 코드가 채운 사실 빈칸 {WARN: "14.0", ...} — LLM 빈칸에 덮어쓰기 금지"""
    problems: list[str] = []

    # 1. 금지 패턴
    for p in _patterns():
        if p.get("scope") == "logic_slots":
            targets = {k: _strip_comments(slots.get(k, "")) for k in LOGIC_SLOTS}
        else:
            targets = {k: _strip_comments(v) for k, v in full_files.items()}
        for where, code in targets.items():
            if p["id"] == "NO_THRESHOLD_LITERAL_IN_LOGIC":
                code = _ARRAY_SIZE.sub("", code)  # std::array<T, 5>·buf[5]의 크기는 임계치가 아니다 — B30
            hits = [m.group(0) for m in p["compiled"].finditer(code)]
            if p["id"] == "NO_THRESHOLD_LITERAL_IN_LOGIC":  # 0.0·1.0은 0·1과 같다 (예: cfg_.warn < 0.0 검증) — B27
                hits = [h for h in hits if _num(h) not in (0.0, 1.0)]
            if hits:
                problems.append(f"[{p['id']}] {p['reason']} (위치: {where}, '{hits[0]}')")

    # 2. 이름 대조 (LLM이 쓴 모든 빈칸의 문자열 리터럴)
    allowed = set(allowed_names)
    for key, code in slots.items():
        for lit in _STRING.findall(_strip_comments(code)):
            if key == "TEST_CASES" and _TEST_PLACEHOLDER.match(lit):  # B30
                continue
            if (_SENSOR_LIKE.match(lit) or _EQP_LIKE.match(lit) or _CHAMBER_LIKE.match(lit)) and lit not in allowed:
                problems.append(f"[UNKNOWN_NAME] '{lit}'는 실제 데이터에 없는 이름이다 (위치: {key}). "
                                f"쓸 수 있는 이름: {', '.join(sorted(allowed))}")

    # 3. 사실 빈칸은 LLM이 바꿀 수 없다 (코드가 채운 값과 다르면 문제)
    for key, val in fixed_values.items():
        if key in slots and slots[key] != val:
            problems.append(f"[FIXED_VALUE] {key}는 사실에서 정해지는 값({val})이다. 바꾸지 말 것 (받은 값: {slots[key]}).")

    return CheckResult(not problems, problems)
