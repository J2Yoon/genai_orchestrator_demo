-- 반도체 불량 분석 데모 DB 스키마 (SQLite)
-- 데이터: mock_data/db/csv/*.csv  /  적재: python mock_data/db/build_sqlite.py

CREATE TABLE product (
  product_id   TEXT PRIMARY KEY,   -- 예: D1X-8G
  product_type TEXT NOT NULL,      -- DRAM / NAND
  die_per_wafer INTEGER NOT NULL
);

CREATE TABLE process_step (
  step_id   TEXT PRIMARY KEY,      -- 예: ETCH_GATE
  step_seq  INTEGER NOT NULL,      -- Route 순서
  step_name TEXT NOT NULL,
  eqp_type  TEXT NOT NULL          -- PHOTO / ETCH / CVD / CMP / IMPLANT / PVD
);

CREATE TABLE equipment (
  eqp_id   TEXT NOT NULL,          -- 예: ETCH-02
  chamber  TEXT NOT NULL,          -- CH-A / CH-B (단일 챔버 설비는 CH-A)
  eqp_type TEXT NOT NULL,
  step_id  TEXT NOT NULL,
  install_date TEXT NOT NULL,
  PRIMARY KEY (eqp_id, chamber)
);

CREATE TABLE lot (
  lot_id     TEXT PRIMARY KEY,     -- 예: LT1116-03
  product_id TEXT NOT NULL,
  start_time TEXT NOT NULL,
  wafer_count INTEGER NOT NULL
);

CREATE TABLE wafer (
  wafer_id TEXT PRIMARY KEY,       -- 예: LT1116-03-W07
  lot_id   TEXT NOT NULL,
  slot_no  INTEGER NOT NULL
);

-- 공정 이력: Wafer가 각 step을 어느 설비/챔버에서 언제 진행했는지
CREATE TABLE wafer_history (
  wafer_id  TEXT NOT NULL,
  step_id   TEXT NOT NULL,
  eqp_id    TEXT NOT NULL,
  chamber   TEXT NOT NULL,
  recipe_id TEXT NOT NULL,
  track_in  TEXT NOT NULL,
  track_out TEXT NOT NULL,
  PRIMARY KEY (wafer_id, step_id)
);

-- 센서 메타 (codegen의 센서 대조 기준)
CREATE TABLE sensor (
  eqp_type  TEXT NOT NULL,
  sensor_id TEXT NOT NULL,         -- 예: RF_REFL_PWR
  sensor_name TEXT NOT NULL,
  unit      TEXT NOT NULL,
  data_type TEXT NOT NULL,         -- REAL
  PRIMARY KEY (eqp_type, sensor_id)
);

-- 레시피 스펙
CREATE TABLE recipe_spec (
  recipe_id TEXT NOT NULL,
  step_id   TEXT NOT NULL,
  sensor_id TEXT NOT NULL,
  target    REAL NOT NULL,
  lsl       REAL NOT NULL,
  usl       REAL NOT NULL,
  PRIMARY KEY (recipe_id, sensor_id)
);

-- FDC: Wafer x step 단위 센서 요약값
CREATE TABLE fdc_summary (
  wafer_id  TEXT NOT NULL,
  step_id   TEXT NOT NULL,
  eqp_id    TEXT NOT NULL,
  chamber   TEXT NOT NULL,
  sensor_id TEXT NOT NULL,
  mean_val  REAL NOT NULL,
  max_val   REAL NOT NULL,
  std_val   REAL NOT NULL,
  PRIMARY KEY (wafer_id, step_id, sensor_id)
);

CREATE TABLE defect_class (
  class_code TEXT PRIMARY KEY,     -- PARTICLE / SCRATCH / RESIDUE / PATTERN_DEFECT / VOID
  class_name TEXT NOT NULL,
  killer_ratio REAL NOT NULL       -- 수율 킬러 확률(참고값)
);

-- 결함 검사 결과 (개별 결함 좌표)
CREATE TABLE defect (
  defect_id  INTEGER PRIMARY KEY,
  wafer_id   TEXT NOT NULL,
  inspect_step TEXT NOT NULL,      -- 검사 시점 step (ETCH_GATE 후 / CMP_ILD 후)
  x_mm REAL NOT NULL,              -- 웨이퍼 중심 기준, 반경 150mm
  y_mm REAL NOT NULL,
  size_um REAL NOT NULL,
  class_code TEXT NOT NULL
);

-- EDS 수율
CREATE TABLE wafer_yield (
  wafer_id   TEXT PRIMARY KEY,
  test_time  TEXT NOT NULL,
  total_die  INTEGER NOT NULL,
  good_die   INTEGER NOT NULL,
  yield_pct  REAL NOT NULL
);

CREATE TABLE bin_code (
  bin_no   INTEGER PRIMARY KEY,
  bin_name TEXT NOT NULL
);

CREATE TABLE wafer_bin (
  wafer_id TEXT NOT NULL,
  bin_no   INTEGER NOT NULL,
  die_count INTEGER NOT NULL,
  PRIMARY KEY (wafer_id, bin_no)
);

-- 설비 이벤트 (PM, 알람)
CREATE TABLE equipment_event (
  event_id   INTEGER PRIMARY KEY,
  eqp_id     TEXT NOT NULL,
  chamber    TEXT NOT NULL,
  event_time TEXT NOT NULL,
  event_type TEXT NOT NULL,        -- PM / ALARM / PART_REPLACE
  description TEXT NOT NULL
);

CREATE INDEX ix_hist_eqp ON wafer_history (eqp_id, chamber, track_in);
CREATE INDEX ix_fdc_eqp ON fdc_summary (eqp_id, chamber, sensor_id);
CREATE INDEX ix_defect_wafer ON defect (wafer_id);
