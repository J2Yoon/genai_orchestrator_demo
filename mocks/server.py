"""계약대로 고정 응답을 주는 mock 에이전트 서버 (원본 architecture-guide 11장).

사용: python -m mocks.server prepare            (고정 산출물 준비, 서버 기동 전 1회)
      python -m mocks.server db|analysis|codegen
- 응답: mock_data/mock_responses/{agent}_agent.json 의 match 키워드가 task에 모두 들어 있으면 그 응답, 아니면 default
- prepare: 고정 산출물(tr-demo-r1, tr-demo-r2, tr-demo-a1)을 공유 저장소에 준비 → 상대 agent가 실제로 읽을 수 있음
"""
import json
import sqlite3
import sys
from functools import lru_cache
from pathlib import Path

import pandas as pd

from contracts import store
from contracts.analysis_schema import AnalysisRecord
from contracts.config import get_settings
from contracts.schemas import AgentRequest, AgentResponse
from contracts.server import make_app, serve

MOCK_AGENTS = ("db", "analysis", "codegen")


def _responses_dir() -> Path:
    return get_settings().mock_data_dir / "mock_responses"


@lru_cache
def load_spec(agent: str) -> dict:
    return json.loads((_responses_dir() / f"{agent}_agent.json").read_text(encoding="utf-8"))


def make_handler(agent: str):
    def handler(req: AgentRequest) -> AgentResponse:
        spec = load_spec(agent)
        text = req.task + " " + " ".join(req.input_refs)
        for item in spec["responses"]:
            if all(k in text for k in item["match"]):
                return AgentResponse.model_validate(item["response"])
        return AgentResponse.model_validate(spec["default"])

    return handler


def prepare_fixtures() -> list[str]:
    """mock 응답이 참조하는 고정 산출물을 실제 DB에서 만들어 저장소에 둔다."""
    db = get_settings().fab_db_path
    if not db.exists():
        raise SystemExit(f"{db} 없음. 먼저 python mock_data/db/build_sqlite.py 실행")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    r1 = pd.read_sql_query(
        """
        SELECT h.wafer_id, w.lot_id, l.product_id, h.eqp_id, h.chamber, h.track_in, y.yield_pct,
               CASE WHEN y.yield_pct <= (CASE l.product_id WHEN 'D1X-8G' THEN 91.5 ELSE 89.0 END) - 5
                    THEN 1 ELSE 0 END AS is_bad
        FROM wafer_history h
        JOIN wafer w ON w.wafer_id = h.wafer_id
        JOIN lot l ON l.lot_id = w.lot_id
        JOIN wafer_yield y ON y.wafer_id = h.wafer_id
        WHERE h.step_id = 'ETCH_GATE' AND h.track_in >= '2026-11-16' AND h.track_in < '2026-11-23'
        ORDER BY h.track_in
        """,
        con,
    )
    r2 = pd.read_sql_query(
        """
        SELECT f.wafer_id, f.step_id, f.eqp_id, f.chamber, f.sensor_id, f.mean_val, f.max_val, f.std_val
        FROM fdc_summary f JOIN wafer_history h ON h.wafer_id = f.wafer_id AND h.step_id = f.step_id
        WHERE f.eqp_id = 'ETCH-02' AND f.sensor_id = 'RF_REFL_PWR'
        ORDER BY h.track_in
        """,
        con,
    )
    con.close()
    store.save_result("tr-demo", r1, result_id="tr-demo-r1")
    store.save_result("tr-demo", r2, result_id="tr-demo-r2")
    raw = json.loads((_responses_dir() / "tr-demo-a1.json").read_text(encoding="utf-8"))
    store.save_analysis(AnalysisRecord.model_validate(raw))
    return ["tr-demo-r1", "tr-demo-r2", "tr-demo-a1"]


def main() -> None:
    agent = sys.argv[1] if len(sys.argv) > 1 else ""
    if agent == "prepare":
        print("prepared:", ", ".join(prepare_fixtures()))
        return
    if agent not in MOCK_AGENTS:
        raise SystemExit(f"usage: python -m mocks.server {{prepare|{'|'.join(MOCK_AGENTS)}}}")
    serve(agent, make_handler(agent))


app_for = lambda agent: make_app(agent, make_handler(agent))  # noqa: E731 - 테스트용

if __name__ == "__main__":
    main()
