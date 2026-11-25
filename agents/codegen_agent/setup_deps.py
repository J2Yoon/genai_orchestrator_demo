"""GoogleTest를 한 번만 받아 빌드·설치해 캐시한다 (요청마다 gtest를 다시 받거나 빌드하지 않기 위해).

사용: .venv\\Scripts\\python -m agents.codegen_agent.setup_deps
결과: {deps_dir}/gtest  (CMake find_package(GTest)가 CMAKE_PREFIX_PATH로 찾는다)
출처: GoogleTest 공식 GitHub 릴리스 (https://github.com/google/googletest)
"""
import shutil
import subprocess
import sys
import urllib.request
import zipfile

from agents.codegen_agent.settings import get_codegen_settings


def gtest_prefix():
    return get_codegen_settings().deps_dir / "gtest"


def is_ready() -> bool:
    return (gtest_prefix() / "lib" / "cmake" / "GTest" / "GTestConfig.cmake").exists()


def main() -> None:
    cfg = get_codegen_settings()
    if is_ready():
        print(f"이미 준비됨: {gtest_prefix()}")
        return
    work = cfg.deps_dir / "_src"
    work.mkdir(parents=True, exist_ok=True)
    zip_path = work / f"googletest-{cfg.gtest_version}.zip"
    url = f"https://github.com/google/googletest/archive/refs/tags/v{cfg.gtest_version}.zip"
    if not zip_path.exists():
        print(f"다운로드: {url}")
        urllib.request.urlretrieve(url, zip_path)  # noqa: S310 - 고정된 공식 주소
    src = work / f"googletest-{cfg.gtest_version}"
    if not src.exists():
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(work)
    build = work / "build"
    shutil.rmtree(build, ignore_errors=True)
    from agents.codegen_agent.builder import _env, tool  # cmake·ninja·g++ 경로를 레지스트리 PATH까지 찾아서

    run = lambda *args: subprocess.run(list(args), check=True, env=_env())  # noqa: E731
    run(tool("cmake"), "-S", str(src), "-B", str(build), "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
        "-DBUILD_GMOCK=OFF", "-Dgtest_force_shared_crt=ON", f"-DCMAKE_INSTALL_PREFIX={gtest_prefix()}",
        f"-DCMAKE_MAKE_PROGRAM={tool('ninja')}", f"-DCMAKE_CXX_COMPILER={tool('g++')}")
    run(tool("cmake"), "--build", str(build))
    run(tool("cmake"), "--install", str(build))
    print(f"완료: {gtest_prefix()}" if is_ready() else "실패: GTestConfig.cmake 없음")
    sys.exit(0 if is_ready() else 1)


if __name__ == "__main__":
    main()
