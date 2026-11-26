"""원시 센서 시계열(sensor_trace) mock 생성 — R2 '테이블 등급별 접근 규칙' 검증용 (docs/roadmap_plan.md).

실제 fab의 FDC 원시 데이터(초 단위 센서 값)를 흉내 낸다. fdc_summary(웨이퍼 × step × 센서 요약)와 맞도록
그 웨이퍼의 평균·표준편차로 값을 만들고, 한 점은 max_val로 둔다(순간적인 튐).
- 대상: ETCH_GATE 공정의 ETCH-02(두 챔버), 2026-11-09 이후, 센서 RF_REFL_PWR·RF_FWD_PWR, 웨이퍼당 POINTS점(STEP_S초 간격, track_in부터)
  (fab.db를 저장소에 함께 올리므로 크기를 줄였다 — 규칙 검증과 데모 질문에는 충분)
- 같은 입력이면 같은 결과(웨이퍼 ID로 시드)

사용: python mock_data/db/sensor_trace.py  → 기존 fab.db에 테이블을 (다시) 만든다. build_sqlite.py도 마지막에 호출한다.
"""
import random
import sqlite3
import sys
import zlib
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB_PATH = HERE / "fab.db"
STEP_ID = "ETCH_GATE"
SENSORS = ("RF_REFL_PWR", "RF_FWD_PWR")
EQP_ID = "ETCH-02"
SINCE = "2026-11-09"
POINTS = 20
STEP_S = 3

DDL = """
DROP TABLE IF EXISTS sensor_trace;
CREATE TABLE sensor_trace (
  wafer_id  TEXT NOT NULL,
  step_id   TEXT NOT NULL,
  eqp_id    TEXT NOT NULL,
  chamber   TEXT NOT NULL,
  sensor_id TEXT NOT NULL,
  ts        TEXT NOT NULL,        -- 'YYYY-MM-DD HH:MM:SS'
  seq       INTEGER NOT NULL,     -- 공정 시작부터 몇 번째 점 (1부터)
  value     REAL NOT NULL,
  PRIMARY KEY (wafer_id, step_id, sensor_id, seq)
);
CREATE INDEX ix_trace_eqp ON sensor_trace (eqp_id, chamber, ts);
"""


def generate(con: sqlite3.Connection) -> int:
    con.executescript(DDL)
    rows = con.execute(
        f"""SELECT f.wafer_id, f.eqp_id, f.chamber, f.sensor_id, f.mean_val, f.max_val, f.std_val, h.track_in
            FROM fdc_summary f JOIN wafer_history h ON h.wafer_id = f.wafer_id AND h.step_id = f.step_id
            WHERE f.step_id = ? AND f.eqp_id = ? AND h.track_in >= ? AND f.sensor_id IN ({",".join("?" * len(SENSORS))})
            ORDER BY f.wafer_id, f.sensor_id""", (STEP_ID, EQP_ID, SINCE, *SENSORS)).fetchall()
    out = []
    for wafer, eqp, ch, sensor, mean, mx, sd, track_in in rows:
        rnd = random.Random(zlib.crc32(f"{wafer}|{sensor}".encode()))
        t0 = datetime.strptime(track_in, "%Y-%m-%d %H:%M:%S")
        vals = [rnd.gauss(mean, max(sd, 1e-6)) for _ in range(POINTS)]
        spike = rnd.randrange(POINTS // 3, POINTS)  # 공정 중반 이후 한 점이 최대값
        vals = [min(v, mx) for v in vals]
        vals[spike] = mx
        for i, v in enumerate(vals):
            out.append((wafer, STEP_ID, eqp, ch, sensor, (t0 + timedelta(seconds=i * STEP_S)).strftime("%Y-%m-%d %H:%M:%S"),
                        i + 1, round(v, 3)))
    con.executemany("INSERT INTO sensor_trace VALUES (?,?,?,?,?,?,?,?)", out)
    con.commit()
    return len(out)


def main(db_path: Path = DB_PATH) -> None:
    con = sqlite3.connect(db_path)
    try:
        n = generate(con)
        wafers = con.execute("SELECT COUNT(DISTINCT wafer_id) FROM sensor_trace").fetchone()[0]
        print(f"sensor_trace     {n:>7} rows ({wafers} wafers x {len(SENSORS)} sensors x {POINTS} points)")
    finally:
        con.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else DB_PATH)
