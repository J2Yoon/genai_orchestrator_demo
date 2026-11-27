---
name: sensor_threshold
description: 설비 센서의 FDC 인터록 기준(WARN/HOLD)을 도출하거나 센서 드리프트를 확인한다 ("인터록 기준", "임계치", "센서가 언제부터 틀어졌나")
---

# 인터록 임계치 도출 / 센서 드리프트

## 언제 쓰는가 / 쓰지 않는가
- 쓴다: 특정 설비·챔버·센서의 WARN/HOLD 기준을 정할 때, 센서가 평소 산포를 벗어난 시점을 찾을 때.
- 쓰지 않는다: 원인 설비를 아직 모를 때 → 먼저 `root_cause_commonality`.

## 근거 문서
- `search_docs("FDC 인터록 임계치 WARN HOLD 설정 기준")` → POL-FDC-001 (판정 단계, 임계치 규칙, 연속 판정, 검증 기준)
- 설비 매뉴얼에서 센서 정상 범위 (예: MAN-ETCH-001)
- **정책은 최신판만**: 검색 결과에 `[구판 — 대체됨]`이 붙은 인터록 정책(구판 Rev)의 기준값·규칙은 쓰지 않는다 — 구판 값이 WARN/HOLD로 이어지지 않게.
  `[비공식 메모]`는 데이터로 확인된 내용만 근거로

## DB에 요청할 데이터
1. "설비 E 챔버 C의 공정 S 웨이퍼별 센서 X 요약값(mean, max), track_in, 수율(yield_pct) — 기간 전체" (한 번에)
2. "공정 S 레시피의 센서 X 스펙(target, LSL, USL)"
3. (선택) 순간적인 튐을 봐야 할 때만 **원시 센서 시계열**: 요약값으로 먼저 대상을 좁힌 뒤
   "웨이퍼 W1, W2, …(불량·정상 몇 장씩)의 공정 S 센서 X 원시 시계열(ts, value)" — 웨이퍼 ID 목록 없이 기간 전체 원시 데이터는 요청하지 않는다

## 계산 (run_python)
```python
df = load(DATA_ID).sort_values("track_in")
df["day"] = df["track_in"].str[:10]
base = {"D1X-8G": 91.5, "N2Y-512": 89.0}
df["bad"] = df["yield_pct"] <= df["product_id"].map(base) - 5 if "product_id" in df else df["yield_pct"] < 85
print(df.groupby("day")[["mean_val"]].mean().round(2))        # 드리프트 모양
normal = df[~df["bad"]]                                           # 정상 구간: 불량이 아닌 웨이퍼, 이상 시작 전
# (이상 시작일을 알면 그 이전만, PM 직후 Seasoning 5장 제외)
mu, sd = normal["mean_val"].mean(), normal["mean_val"].std()
warn = round(max(normal["mean_val"].quantile(0.99), mu + 3 * sd), 1)
bad = df[df["bad"]]["mean_val"]
hold = round(min(bad.quantile(0.10), mu + 6 * sd), 1) if len(bad) else round(mu + 6 * sd, 1)
print(dict(mu=round(mu, 2), sd=round(sd, 2), warn=warn, hold=hold))
# 재생 검증: 시간순으로 '최근 3장 중 2장 ≥ hold'면 HOLD → 불량 사전 차단 수 / 정상 오차단 수
```

## 판정 규칙 (POL-FDC-001)
- WARN = 정상 구간 p99 또는 평균+3σ, HOLD = 불량 연관 구간 p10 또는 평균+6σ 중 작은 값.
- **warn ≤ hold ≤ 레시피 USL**. 넘으면 레시피 인터록이 우선이므로 USL 이하로 조정하고 이유를 적는다.
- HOLD는 연속 판정(기본 최근 3장 중 2장).
- 정상 구간에 이상 웨이퍼·PM 직후 웨이퍼를 섞지 않는다.

## 차트
- `make_chart(line)`: **센서 일별 평균(또는 웨이퍼 순서별 값)** 에 `reference_lines=[{"label":"WARN","value":…},{"label":"HOLD","value":…},{"label":"USL","value":…}]` — 기준이 데이터의 어디에 걸리는지 보여 준다.

## 결과 구성
- 결론: 센서, WARN/HOLD 값, 연속 판정 조건
- 핵심 수치: 정상 평균·σ, 이상 구간 값, 레시피 스펙, (재생 검증 시) 사전 차단 수·오차단 수
- 근거: 계산 방법, [POL-FDC-001]
- 가정과 한계: 정상 구간 정의, 웨이퍼 요약값 기준(실시간 트레이스 아님)
- `save_analysis`: type=threshold, verdict=cause_found(드리프트가 있으면) 또는 inconclusive, root_cause(설비·챔버·공정), thresholds=[{sensor, stat:"mean", unit, warn, hold, window:3, min_hits:2, method, recipe_usl}]
  - sensor는 **센서 ID만** (예: HEATER_TEMP). 통계 이름을 붙이지 않는다(`HEATER_TEMP_mean` ✗) — 평균·최대는 stat 칸에. 공정도 ID로(예: CVD_ILD)

## 흔한 함정
- 이상 구간이 섞인 데이터로 평균·σ를 잡으면 기준이 너무 높아진다.
- 스펙(USL) 안의 드리프트도 불량을 만든다 — 스펙만 보고 "정상"이라고 하지 않는다.
- 단위(W, mTorr, degC)를 thresholds.unit에 정확히.
