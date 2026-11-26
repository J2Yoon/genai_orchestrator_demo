"""D0 평가 채점 로직 검증. 정답 SQL을 그대로 실행해 응답을 흉내 내면 전 문항이 맞아야 한다."""
import pandas as pd
import pytest

from contracts import store
from contracts.schemas import AgentResponse, Artifact
from eval.compare import match
from eval.run_db_eval import gold_frame, grade, load_items

ITEMS = load_items(None)


def _as_response(df: pd.DataFrame) -> AgentResponse:
    """DB agent 응답 형식 흉내: 50행 이하는 ```csv 블록, 초과는 result 산출물."""
    if len(df) > store.SMALL_RESULT_ROWS:
        rid = store.save_result("tr-eval", df)
        return AgentResponse.ok("[조건] ...\n요약", artifacts=[Artifact(kind="result", id=rid, summary="s")])
    return AgentResponse.ok("[조건] ...\n```csv\n" + df.to_csv(index=False) + "```")


def test_item_counts():
    levels = [it["level"] for it in ITEMS]
    assert len(ITEMS) == 33  # 30 + 원시 테이블 문항 W01~W03 (R2)
    assert (levels.count("easy"), levels.count("medium"), levels.count("hard"), levels.count("reject")) == (10, 12, 5, 6)


@pytest.mark.parametrize("item", [it for it in ITEMS if "gold_sql" in it], ids=lambda it: it["id"])
def test_gold_answer_is_graded_correct(item):
    df = gold_frame(item["gold_sql"])
    assert grade(item, _as_response(df))[0] == "correct"


@pytest.mark.parametrize("item", [it for it in ITEMS if "expected_error_kind" in it], ids=lambda it: it["id"])
def test_refusals(item):
    right = AgentResponse.fail("x", kind=item["expected_error_kind"])
    assert grade(item, right)[0] == "refused_ok"
    assert grade(item, AgentResponse.ok("```csv\na\n1\n```"))[0] == "refused_wrong"


def test_match_rules():
    gold = pd.DataFrame({"eqp": ["A", "B"], "y": [90.123, 78.1]})
    # 컬럼명·순서 다르고 추가 컬럼 있어도 일치
    assert match(gold, pd.DataFrame({"n": [5, 6], "rate": ["78.10", "90.12"], "e": ["B", "A"]}))[0]
    # 값 틀림
    assert not match(gold, pd.DataFrame({"e": ["A", "B"], "r": [90.12, 77.0]}))[0]
    # 열별 값은 같지만 행 조합이 뒤섞임
    assert not match(gold, pd.DataFrame({"e": ["A", "B"], "r": [78.1, 90.12]}))[0]
    # 행 수 다름
    assert not match(gold, gold.head(1))[0]
    # ordered
    seq = pd.DataFrame({"s": ["P", "E", "C"]})
    assert match(seq, seq, ordered=True)[0]
    assert not match(seq, seq.iloc[::-1], ordered=True)[0]


def test_avg_yield_is_wrong_for_m01():
    """M01: AVG(yield_pct)로 계산하면 오답이어야 한다 (die 합계 규칙)."""
    m01 = next(it for it in ITEMS if it["id"] == "M01")
    avg = gold_frame("SELECT ROUND(AVG(yield_pct), 2) FROM wafer_yield WHERE wafer_id LIKE 'LT1120-02-%'")
    gold = gold_frame(m01["gold_sql"])
    if avg.iloc[0, 0] != gold.iloc[0, 0]:
        assert grade(m01, _as_response(avg))[0] == "wrong"


def test_missing_table_is_wrong():
    item = next(it for it in ITEMS if it["id"] == "E01")
    assert grade(item, AgentResponse.ok("LT1120-02는 D1X-8G입니다"))[0] == "wrong"
