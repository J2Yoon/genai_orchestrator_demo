"""코드 생성 agent 설정값 (plan.md 3.9·7장). 모두 환경변수로 바꿀 수 있다."""
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CodegenSettings:
    build_root: Path  # 빌드 작업 폴더 (ASCII 경로 — MinGW·CMake가 한글 경로에서 문제를 일으킬 수 있음)
    deps_dir: Path  # GoogleTest 설치 캐시
    gtest_version: str
    cmake_timeout: int
    build_timeout: int
    run_timeout: int
    max_fix: int
    db_call_limit: int
    request_budget: int


def get_codegen_settings() -> CodegenSettings:
    base = Path(os.getenv("FAB_CODEGEN_ROOT", Path(tempfile.gettempdir()) / "fab_codegen"))
    return CodegenSettings(
        build_root=base / "builds",
        deps_dir=Path(os.getenv("FAB_CODEGEN_DEPS", base / "deps")),
        gtest_version=os.getenv("FAB_GTEST_VERSION", "1.14.0"),
        cmake_timeout=int(os.getenv("CODEGEN_CMAKE_TIMEOUT", 60)),
        build_timeout=int(os.getenv("CODEGEN_BUILD_TIMEOUT", 90)),
        run_timeout=int(os.getenv("CODEGEN_RUN_TIMEOUT", 20)),
        max_fix=int(os.getenv("CODEGEN_MAX_FIX", 3)),
        db_call_limit=int(os.getenv("CODEGEN_DB_CALL_LIMIT", 3)),
        request_budget=int(os.getenv("CODEGEN_REQUEST_BUDGET", 210)),
    )
