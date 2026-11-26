"""CSV mock 데이터를 SQLite 파일(fab.db)로 적재한다. 표준 라이브러리만 사용.

사용: python mock_data/db/build_sqlite.py
결과: mock_data/db/fab.db (기존 파일은 덮어씀)
"""
import csv
import sqlite3
from pathlib import Path

HERE = Path(__file__).resolve().parent
CSV_DIR = HERE / "csv"
DB_PATH = HERE / "fab.db"

# 스키마 순서대로 적재
TABLES = [
    "product", "process_step", "equipment", "lot", "wafer", "wafer_history",
    "sensor", "recipe_spec", "fdc_summary", "defect_class", "defect",
    "wafer_yield", "bin_code", "wafer_bin", "equipment_event",
]


def main() -> None:
    if DB_PATH.exists():
        DB_PATH.unlink()
    con = sqlite3.connect(DB_PATH)
    con.executescript((HERE / "schema.sql").read_text(encoding="utf-8"))
    for table in TABLES:
        with open(CSV_DIR / f"{table}.csv", encoding="utf-8", newline="") as f:
            reader = csv.reader(f)
            header = next(reader)
            rows = [r for r in reader if r]
        marks = ",".join("?" * len(header))
        con.executemany(f"INSERT INTO {table} ({','.join(header)}) VALUES ({marks})", rows)
        print(f"{table:<16} {len(rows):>7} rows")
    con.commit()
    import sensor_trace  # 원시 센서 시계열 (R2 검증용, CSV 없이 fdc_summary에서 생성)
    n = sensor_trace.generate(con)
    print(f"{'sensor_trace':<16} {n:>7} rows")
    con.close()
    print(f"-> {DB_PATH}")


if __name__ == "__main__":
    main()
