"""run_python 실행기 (plan.md 3.3). 계산은 LLM이 아니라 이 코드가 한다.

격리 (Docker 없음 — 데모 한정):
  1. AST 검사: 허용 모듈만 import, 위험 이름(open·exec·eval·__import__ 등)·dunder 속성 접근 금지
  2. 별도 프로세스(python -I): 부모의 환경변수(API 키 등)를 넘기지 않음, 임시 폴더에서 실행
  3. 타임아웃, 출력 길이 제한
  4. 데이터는 이번 요청에서 등록된 data_id 파일만 읽기, 쓰기는 save()로 임시 폴더에만 → 부모가 저장소에 등록
"""
import ast
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from contracts import cancel, store

_RUNNER = Path(__file__).resolve().parent / "sandbox_runner.py"
ALLOWED_MODULES = {"pandas", "numpy", "scipy", "math", "statistics", "datetime", "collections", "itertools",
                   "re", "json", "functools", "operator", "decimal", "fractions", "string", "textwrap"}
FORBIDDEN_NAMES = {"open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars", "input",
                   "breakpoint", "exit", "quit", "getattr", "setattr", "delattr", "help", "memoryview"}
_FORBIDDEN_METHODS = {"to_csv", "to_parquet", "to_excel", "to_pickle", "to_json", "to_sql", "to_hdf", "to_feather",
                      "read_csv", "read_parquet", "read_excel", "read_pickle", "read_sql", "read_json", "read_html",
                      "read_hdf", "read_feather", "savetxt", "loadtxt", "save", "load", "fromfile", "tofile"}


@dataclass
class RunResult:
    ok: bool
    output: str
    saved: list[dict] = field(default_factory=list)  # [{data_id, description, rows}]
    error: str = ""


def check_code(code: str) -> str | None:
    """위반 사유 문자열, 통과면 None."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"문법 오류: {e.msg} (줄 {e.lineno})"
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            for n in names:
                if n.split(".")[0] not in ALLOWED_MODULES:
                    return f"허용되지 않는 import: {n} (허용: pandas, numpy, scipy, math, statistics 등)"
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            return f"허용되지 않는 이름: {node.id}"
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                return f"허용되지 않는 속성 접근: {node.attr}"
            # load()/save() 함수 자체는 허용, 객체의 파일 입출력 메서드(df.to_csv, pd.read_csv 등)는 금지
            if node.attr in _FORBIDDEN_METHODS:
                return f"파일 입출력 메서드는 쓸 수 없다: .{node.attr} (데이터는 load(data_id), 저장은 save(df, 설명))"
    return None


def _clean_env() -> dict[str, str]:
    """API 키 등은 넘기지 않는다. Windows에서 numpy DLL 로딩에 필요한 최소 변수만."""
    keep = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "PYTHONIOENCODING")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run_code(code: str, data_ids: list[str], trace_id: str, timeout: int = 30, max_chars: int = 6000) -> RunResult:
    reason = check_code(code)
    if reason:
        return RunResult(False, "", error=f"[거부] {reason}")
    data = {}
    for did in data_ids:
        try:
            data[did] = str(store.local_path(did))  # 계산 프로세스에 넘길 로컬 파일 (S3면 내려받은 캐시) — R4
        except store.StoreError:
            continue
    with tempfile.TemporaryDirectory(prefix="ana_") as tmp:
        payload = json.dumps({"code": code, "data": data, "save_dir": tmp}, ensure_ascii=False)
        try:
            proc = cancel.run_process(  # 계산 도중 취소되면 프로세스를 끝낸다 (U7)
                [sys.executable, "-I", str(_RUNNER)], input=payload, text=True,
                encoding="utf-8", timeout=timeout, cwd=tmp, env=_clean_env(),
            )
        except subprocess.TimeoutExpired:
            return RunResult(False, "", error=f"[시간 초과] {timeout}초 안에 끝나지 않았다. 데이터를 줄이거나 계산을 단순하게 하라.")
        stdout = proc.stdout or ""
        saved_meta: list[dict] = []
        if "__SAVED__" in stdout:
            stdout, _, tail = stdout.rpartition("__SAVED__")
            try:
                saved_meta = json.loads(tail.strip() or "[]")
            except json.JSONDecodeError:
                saved_meta = []
        error = ""
        if "__ERROR__" in stdout:
            stdout, _, error = stdout.partition("__ERROR__")
            error = error.strip()
        if proc.returncode != 0 and not error:
            error = (proc.stderr or "").strip()[-1500:] or f"종료 코드 {proc.returncode}"
        saved = []
        for m in saved_meta:
            df = pd.read_parquet(Path(tmp) / f"{m['name']}.parquet")
            rid = store.save_result(trace_id or "tr-analysis", df)
            stdout = stdout.replace(m["name"], rid)
            saved.append({"data_id": rid, "description": m["description"], "rows": m["rows"]})
    stdout = stdout.strip()
    if len(stdout) > max_chars:
        stdout = stdout[:max_chars] + f"\n… (출력 {len(stdout)}자 중 {max_chars}자만 표시. 요약해서 print 하라)"
    return RunResult(not error, stdout, saved, error)
