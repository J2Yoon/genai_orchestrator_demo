"""⑦⑧ 프로젝트 조립 → 빌드 → 단위 테스트 → 과거 데이터 재생 (plan.md 3.8). LLM 없음.

- 작업 폴더는 ASCII 임시 경로(settings.build_root). 프로젝트 경로에 한글이 있어 MinGW·CMake 문제를 피한다.
- 실행 격리(데모 한정, Docker 없음): 금지 패턴 검사를 통과한 코드만 컴파일, 임시 폴더, 환경변수 최소화(API 키 제거), 단계별 타임아웃.
"""
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from agents.codegen_agent.settings import get_codegen_settings
from agents.codegen_agent.setup_deps import gtest_prefix, is_ready
from contracts import cancel
from contracts.config import get_settings
from contracts.tool_hooks import guarded_run

TEMPLATES = get_settings().mock_data_dir / "codegen_templates"
RAG_CODE = get_settings().mock_data_dir / "rag_code"
COMMON_HEADERS = ["consecutive_judge.hpp", "sensor_source.hpp"]  # 사내 공용 헤더 (예시 코드에서 그대로 재사용)
_SLOT = re.compile(r"\{\{([A-Z_]+)\}\}")


@dataclass
class StepResult:
    name: str
    ok: bool
    seconds: float
    output: str = ""
    denied: bool = False  # 권한 hook이 막음 (코드를 고쳐도 소용없다 → 수정 루프 중단)

    @property
    def status(self) -> str:  # 감사 로그의 outcome(ok/error)용
        return "ok" if self.ok else "error"


@dataclass
class BuildResult:
    ok: bool
    stage: str  # 실패한 단계 또는 "done"
    steps: list[StepResult] = field(default_factory=list)
    tests_passed: int = 0
    tests_total: int = 0
    replay: dict | None = None
    work_dir: Path | None = None

    def error_text(self, limit: int = 3000) -> str:
        """실패 단계의 출력. 빌드 실패면 컴파일러의 error 줄(+다음 2줄)만 — 긴 명령줄에 묻히지 않게 (LLM 수정용)."""
        bad = next((s for s in self.steps if not s.ok), None)
        if not bad:
            return ""
        if bad.name == "build":
            lines = bad.output.splitlines()
            picked: list[str] = []
            for i, line in enumerate(lines):
                if "error" in line.lower() and "g++" not in line.lower():
                    picked += [re.sub(r"^.*?/(src|tests|include)/", r"\1/", line)] + lines[i + 1:i + 3]
            if picked:
                return "\n".join(dict.fromkeys(picked))[:limit]
        return bad.output[-limit:]


ONE_LINE_SLOTS = {"PURPOSE", "ANALYSIS_ID", "CLASS_DOC"}  # 템플릿에서 // 주석 안에 들어가는 빈칸


def fill(template: str, values: dict[str, str]) -> str:
    """{{KEY}}를 채운다. 값이 없는 빈칸이 남으면 오류 (템플릿과 생성 결과가 어긋난 것).
    주석 안 빈칸에 줄바꿈이 들어가면 다음 줄이 코드가 되어 버리므로 한 줄로 만든다."""
    def value(m):
        key = m.group(1)
        v = values.get(key, m.group(0))
        return " ".join(v.split()) if key in ONE_LINE_SLOTS else v

    out = _SLOT.sub(value, template)
    left = sorted(set(_SLOT.findall(out)))
    if left:
        raise ValueError(f"채워지지 않은 빈칸: {left}")
    return out


def assemble(work: Path, module: str, slots: dict[str, str], sensors_header: str) -> dict[str, str]:
    """프로젝트 파일을 만든다. 반환: {상대경로: 내용} (산출물 저장용)."""
    t = lambda name: (TEMPLATES / name).read_text(encoding="utf-8")  # noqa: E731
    values = {**slots, "MODULE_NAME": module, "PROJECT_NAME": module}
    files = {
        "CMakeLists.txt": fill(t("CMakeLists.txt.tmpl"), values),
        f"include/{module}.hpp": fill(t("interlock.hpp.tmpl"), values),
        f"src/{module}.cpp": fill(t("interlock.cpp.tmpl"), values),
        f"tests/{module}_test.cpp": fill(t("test.cpp.tmpl"), values),
        "tests/replay_main.cpp": fill(t("replay_main.cpp.tmpl"), values),
        "include/sensors.generated.hpp": sensors_header,
    }
    for h in COMMON_HEADERS:
        files[f"include/{h}"] = (RAG_CODE / h).read_text(encoding="utf-8")
    for rel, text in files.items():
        p = work / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return files


def write_replay_data(work: Path, fdc: pd.DataFrame, labels: pd.DataFrame) -> None:
    """fdc: wafer_id, step_id, eqp_id, chamber, sensor_id, mean_val, max_val, std_val (track_in 순으로 정렬돼 있어야 함)
    labels: wafer_id, is_bad"""
    d = work / "data"
    d.mkdir(parents=True, exist_ok=True)
    cols = ["wafer_id", "step_id", "eqp_id", "chamber", "sensor_id", "mean_val", "max_val", "std_val"]
    fdc[cols].to_csv(d / "fdc.csv", index=False)
    labels[["wafer_id", "is_bad"]].astype({"is_bad": int}).to_csv(d / "labels.csv", index=False)


def _registry_path() -> str:
    """Windows 레지스트리의 사용자+시스템 PATH. 설치 직후 띄운 프로세스는 옛 PATH를 물려받아 cmake·g++를 못 찾을 수 있다."""
    if os.name != "nt":
        return ""
    import winreg

    parts = []
    for root, key in ((winreg.HKEY_CURRENT_USER, "Environment"),
                      (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
        try:
            with winreg.OpenKey(root, key) as k:
                parts.append(os.path.expandvars(winreg.QueryValueEx(k, "Path")[0]))
        except OSError:
            continue
    return os.pathsep.join(parts)


def _path() -> str:
    return os.pathsep.join(p for p in (os.environ.get("PATH", ""), _registry_path()) if p)


def tool(name: str) -> str:
    """cmake·ninja·g++의 실제 경로. 못 찾으면 이름 그대로(실행 시 '실행 파일 없음'으로 보고)."""
    return shutil.which(name, path=_path()) or name


def _env() -> dict[str, str]:
    keep = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATHEXT", "COMSPEC")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["PATH"] = _path()  # g++·ninja가 서로를 찾을 수 있게
    return env


HOOK_TOOL = {"configure": "build", "build": "build", "test": "test", "replay": "replay"}  # 단계 → 권한 설정의 도구 이름


def _run(name: str, args: list[str], cwd: Path, timeout: int) -> StepResult:
    """단계 실행 한 번 — 실행 전 권한 확인과 감사 로그(contracts.tool_hooks)를 거친다."""
    hook_args = {"step": name, "cmd": " ".join([Path(args[0]).name, *args[1:]]), "cwd": cwd.name}
    ran, out = guarded_run("codegen", HOOK_TOOL.get(name, name), hook_args, lambda: _exec(name, args, cwd, timeout))
    return out if ran else StepResult(name, False, 0.0, f"[권한 없음] {out}", denied=True)


def _exec(name: str, args: list[str], cwd: Path, timeout: int) -> StepResult:
    t0 = time.perf_counter()
    try:
        p = cancel.run_process(args, cwd=cwd, text=True, encoding="utf-8", errors="replace",
                               timeout=timeout, env=_env())  # 빌드 도중 취소되면 프로세스 트리를 끝낸다 (U7)
        out = (p.stdout or "") + (p.stderr or "")
        return StepResult(name, p.returncode == 0, round(time.perf_counter() - t0, 1), out.strip())
    except subprocess.TimeoutExpired:
        return StepResult(name, False, round(time.perf_counter() - t0, 1), f"{timeout}초 안에 끝나지 않음")
    except FileNotFoundError as e:
        return StepResult(name, False, 0.0, f"실행 파일 없음: {e}")


_GTEST_SUMMARY = re.compile(r"\[\s*PASSED\s*\]\s*(\d+) test")
_GTEST_TOTAL = re.compile(r"Running (\d+) tests? from")


def build_and_test(work: Path, module: str, with_replay: bool = True) -> BuildResult:
    cfg = get_codegen_settings()
    if not is_ready():
        return BuildResult(False, "deps", [StepResult("deps", False, 0, "GoogleTest 캐시가 없다. "
                                                     "python -m agents.codegen_agent.setup_deps 를 먼저 실행하라.")])
    res = BuildResult(False, "configure", work_dir=work)
    build = work / "build"
    steps = [
        ("configure", [tool("cmake"), "-S", ".", "-B", "build", "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
                       "-DFAB_SANITIZE=OFF", f"-DCMAKE_PREFIX_PATH={gtest_prefix()}",
                       f"-DCMAKE_MAKE_PROGRAM={tool('ninja')}", f"-DCMAKE_CXX_COMPILER={tool('g++')}"], cfg.cmake_timeout),
        ("build", [tool("cmake"), "--build", "build"], cfg.build_timeout),
    ]
    for name, args, to in steps:
        r = _run(name, args, work, to)
        res.steps.append(r)
        if not r.ok:
            res.stage = "denied" if r.denied else name
            return res

    r = _run("test", [str(build / f"{module}_test.exe")], work, cfg.run_timeout)
    res.steps.append(r)
    m_pass, m_total = _GTEST_SUMMARY.search(r.output), _GTEST_TOTAL.search(r.output)
    res.tests_passed = int(m_pass.group(1)) if m_pass else 0
    res.tests_total = int(m_total.group(1)) if m_total else 0
    if not r.ok:
        res.stage = "denied" if r.denied else "test"
        return res

    if with_replay:
        r = _run("replay", [str(build / f"{module}_replay.exe"), "data/fdc.csv", "data/labels.csv"], work, cfg.run_timeout)
        res.steps.append(r)
        if not r.ok:
            res.stage = "denied" if r.denied else "replay"
            return res
        try:
            res.replay = json.loads(r.output.strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            r.ok = False
            r.output += "\n재생 결과(JSON)를 읽지 못했다"
            res.stage = "replay"
            return res
    res.ok, res.stage = True, "done"
    return res


def new_work_dir(trace_id: str) -> Path:
    root = get_codegen_settings().build_root
    work = root / re.sub(r"[^A-Za-z0-9_-]", "_", trace_id)
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    return work


def collect_sources(work: Path) -> dict[str, str]:
    """산출물로 저장할 파일(빌드 폴더·데이터 제외)."""
    out = {}
    for p in work.rglob("*"):
        rel = p.relative_to(work).as_posix()
        if p.is_file() and not rel.startswith(("build/", "data/")):
            out[rel] = p.read_text(encoding="utf-8")
    return out
