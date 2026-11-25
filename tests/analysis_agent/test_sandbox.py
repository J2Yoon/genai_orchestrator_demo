"""A2 계산 실행기 (LLM 없음)."""
import os

import pandas as pd
import pytest

from agents.analysis_agent.sandbox import check_code, run_code
from contracts import store


@pytest.fixture
def data_id():
    df = pd.DataFrame({"chamber": ["CH-A", "CH-A", "CH-B", "CH-B"], "yield_pct": [91.0, 90.0, 78.0, 77.0],
                       "is_bad": [0, 0, 1, 1]})
    return store.save_result("tr-sb", df)


def test_calculation_and_load(data_id):
    code = (f"df = load('{data_id}')\n"
            "g = df.groupby('chamber')['yield_pct'].mean()\n"
            "print(g.round(2).to_dict())\n"
            "t = stats.chi2_contingency([[2, 0], [0, 2]])\n"
            "print(round(float(t.pvalue), 3))")
    r = run_code(code, [data_id], "tr-sb")
    assert r.ok, r.error
    assert "'CH-A': 90.5" in r.output and "'CH-B': 77.5" in r.output


def test_die_yield_is_die_weighted():  # B32: 단순 평균이 아니라 SUM(good_die)/SUM(total_die)
    df = pd.DataFrame({"chamber": ["CH-A", "CH-A", "CH-B"], "good_die": [90, 400, 300], "total_die": [100, 500, 400],
                       "yield_pct": [90.0, 80.0, 75.0]})
    rid = store.save_result("tr-sb", df)
    r = run_code(f"df = load('{rid}')\nprint(die_yield(df))\nprint(die_yield(df, 'chamber').to_dict())", [rid], "tr-sb")
    assert r.ok, r.error
    assert "79.0" in r.output  # 790/1000 (단순 평균이면 81.67)
    assert "'CH-A': 81.67" in r.output and "'CH-B': 75.0" in r.output  # 490/600 (단순 평균이면 85.0)


def test_die_yield_without_die_columns_warns(data_id):
    r = run_code(f"print(die_yield(load('{data_id}')))", [data_id], "tr-sb")
    assert r.ok and "[주의]" in r.output and "84.0" in r.output


def test_save_registers_new_result(data_id):
    r = run_code(f"df = load('{data_id}')\nname = save(df[df.is_bad == 1], '불량만')\nprint('saved', name)", [data_id], "tr-sb")
    assert r.ok and len(r.saved) == 1 and r.saved[0]["rows"] == 2
    new_id = r.saved[0]["data_id"]
    assert new_id.startswith("tr-sb-r") and new_id in r.output  # 출력의 임시 이름이 실제 ID로 바뀜
    assert len(store.load_result(new_id)) == 2


@pytest.mark.parametrize("code,word", [
    ("import os\nprint(os.listdir('.'))", "import"),
    ("import subprocess", "import"),
    ("from pathlib import Path", "import"),
    ("open('x.txt', 'w')", "open"),
    ("eval('1+1')", "eval"),
    ("__import__('os')", "__import__"),
    ("x = (1).__class__.__bases__", "속성"),
    ("pd.read_csv('C:/secret.csv')", "파일 입출력"),
    ("df = pd.DataFrame()\ndf.to_csv('out.csv')", "파일 입출력"),
    ("getattr(pd, 'read_csv')('x')", "getattr"),
])
def test_forbidden_code_rejected(code, word):
    assert word in (check_code(code) or "")
    r = run_code(code, [], "tr-sb")
    assert not r.ok and r.error.startswith("[거부]")


def test_api_key_not_visible(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-should-not-leak")
    # os는 import할 수 없으므로, 허용 모듈로 우회 시도가 불가능한지 + 자식 환경에 키가 없는지 둘 다 본다
    r = run_code("import numpy as np\nprint('ok')", [], "tr-sb")
    assert r.ok and "sk-test" not in r.output
    from agents.analysis_agent.sandbox import _clean_env
    assert "ANTHROPIC_API_KEY" not in _clean_env() and os.environ["ANTHROPIC_API_KEY"]


def test_runtime_error_and_unknown_data():
    r = run_code("print(1/0)", [], "tr-sb")
    assert not r.ok and "ZeroDivisionError" in r.error
    r = run_code("load('tr-none-r000000')", ["tr-none-r000000"], "tr-sb")
    assert not r.ok and "없는 data_id" in r.error


def test_timeout_and_output_limit():
    r = run_code("while True:\n    pass", [], "tr-sb", timeout=2)
    assert not r.ok and r.error.startswith("[시간 초과]")
    r = run_code("print('x' * 10000)", [], "tr-sb", max_chars=100)
    assert r.ok and "100자만 표시" in r.output
