"""실행 결과 비교 (원본 performance-plan 작업 0 '비교 방법').

- SQL 문자열이 아니라 실행 결과 데이터로 비교
- 정답 컬럼마다, 에이전트 결과에 값이 같은 컬럼이 하나씩 있으면 일치 (컬럼명·추가 컬럼·컬럼 순서 무관)
- 행 순서는 ordered=True일 때만 비교
- 숫자는 소수 2자리로 반올림, 문자열은 앞뒤 공백 제거
"""
import io
import re

import pandas as pd

from contracts import store
from contracts.schemas import AgentResponse

CSV_BLOCK = re.compile(r"```csv\s*\n(.*?)```", re.S)


def _norm(v) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    try:
        f = float(v)
        return f"{round(f, 2):.2f}"
    except (TypeError, ValueError):
        return str(v).strip()


def _columns(df: pd.DataFrame) -> list[list[str]]:
    return [[_norm(v) for v in df.iloc[:, i].tolist()] for i in range(df.shape[1])]


def match(gold: pd.DataFrame, got: pd.DataFrame, ordered: bool = False) -> tuple[bool, str]:
    if len(gold) != len(got):
        return False, f"행 수 다름 (정답 {len(gold)}, 응답 {len(got)})"
    if len(gold) == 0:
        return True, "둘 다 0행"
    gold_cols, got_cols = _columns(gold), _columns(got)
    key = (lambda c: c) if ordered else sorted
    order: list[int] = []
    for gi, gc in enumerate(gold_cols):
        found = next((j for j, c in enumerate(got_cols) if j not in order and key(c) == key(gc)), None)
        if found is None:
            return False, f"정답 컬럼 '{gold.columns[gi]}'과 같은 값의 컬럼 없음"
        order.append(found)
    if not ordered and len(gold_cols) > 1:
        # 열별로는 맞아도 행 조합이 섞인 경우 확인: 매칭된 열만 뽑아 행 집합 비교
        gold_rows = sorted(zip(*gold_cols))
        got_rows = sorted(zip(*[got_cols[j] for j in order]))
        if gold_rows != got_rows:
            return False, "열 값은 같지만 행 조합이 다름"
    return True, "일치"


def extract_frame(resp: AgentResponse) -> pd.DataFrame | None:
    """응답에서 결과 표를 꺼낸다: result 산출물(Parquet) 우선, 없으면 result 안의 ```csv 블록."""
    rid = next((a.id for a in resp.artifacts if a.kind == "result"), None) or resp.result_id
    if rid:
        try:
            return store.load_result(rid)
        except store.StoreError:
            return None
    m = CSV_BLOCK.search(resp.result or "")
    if not m:
        return None
    return pd.read_csv(io.StringIO(m.group(1)), dtype=str, keep_default_na=False)
