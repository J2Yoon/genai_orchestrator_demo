---
name: sensor_correlation
description: 설비 센서(FDC)·공정 변수와 수율·결함의 상관관계를 본다 ("어떤 센서가 수율과 관련 있나", "상관 분석", "반사전력이 높을수록 불량이 많나")
---

# 상관성 분석 (센서·변수 ↔ 수율·결함)

## 언제 쓰는가 / 쓰지 않는가
- 쓴다: 여러 센서 중 수율·결함과 관련이 큰 것 찾기, 특정 센서와 수율의 관계 크기·방향 확인, "높을수록 나빠지나" 같은 질문.
- 쓰지 않는다: 원인 설비·챔버를 아직 모르는 수율 하락 → 먼저 `root_cause_commonality`. 기준값(WARN/HOLD) 도출 → `sensor_threshold`.

## 근거 문서
- 설비 매뉴얼의 센서 의미·정상 범위 (`search_docs("<공정> 센서 정상 범위")`)
- 결함 가이드·Troubleshooting에서 센서와 결함 유형의 연결 (`search_docs("<결함 유형> 원인 센서")`)

## DB에 요청할 데이터 (한 번에)
- "기간 X~Y 공정 S를 진행한 웨이퍼별 설비, 챔버, track_in, 제품, 수율(yield_pct), 그리고 그 공정의 FDC 센서 요약값(mean)을 센서별 열로(웨이퍼 1행)"
  - 센서를 열로 피벗하지 않으면 행이 센서 수만큼 늘어 느리고 상관 계산 전에 다시 피벗해야 한다.
- 결함과의 상관이면 "웨이퍼별 결함 유형별 개수(그 공정 직후 검사)"를 같은 키(wafer_id)로 함께.

## 계산 (run_python)
```python
df = load(DATA_ID)
sensors = [c for c in df.columns if c.isupper() and pd.api.types.is_numeric_dtype(df[c])]   # 센서 열
target = "yield_pct"
rows = []
for s in sensors:
    sub = df[[s, target]].dropna()
    r, p = stats.pearsonr(sub[s], sub[target])
    rho, p_s = stats.spearmanr(sub[s], sub[target])
    rows.append({"sensor": s, "pearson_r": round(r, 3), "spearman_rho": round(rho, 3), "p": float(f"{p_s:.2g}"), "n": len(sub)})
res = pd.DataFrame(rows).sort_values("spearman_rho", key=abs, ascending=False)
print(res.to_string(index=False))
# 그룹 나누어 확인: 상관이 한 챔버에서만 나오는지 (전체 상관이 그룹 차이 때문에 생기는 착시 방지)
for (e, ch), g in df.groupby(["eqp_id", "chamber"]):
    if len(g) >= 20:
        print(e, ch, round(stats.spearmanr(g[TOP_SENSOR], g[target])[0], 3), len(g))
# 차트용: 상위 센서를 구간으로 나눠 구간별 평균 수율
df["bin"] = pd.qcut(df[TOP_SENSOR], 8, duplicates="drop").astype(str)
binned = df.groupby("bin", observed=True).agg(sensor_mid=(TOP_SENSOR, "median"), yield_mean=(target, "mean")).round(2).reset_index()
save(binned.sort_values("sensor_mid"), "센서 구간별 평균 수율")
```

## 판정
- |Spearman ρ| ≥ 0.5 이고 p < 0.01 → "강한 관련", 0.3~0.5 → "중간", 그 아래 → "관련 약함".
- **상관은 인과가 아니다.** 결론에 "관련이 크다"까지만 쓰고, 원인이라고 하려면 시점·챔버 특이성·결함 시그니처(→ `root_cause_commonality` 기준)가 필요하다고 적는다.
- 전체에서만 상관이 있고 챔버별로 나누면 사라지면, 그룹 차이 때문에 생긴 상관일 수 있다 → 그 사실을 근거에 적는다.
- verdict: 강한 관련 센서가 특정 설비·챔버에서 확인되면 cause_found(root_cause에 그 공정·설비·챔버), 관련은 있지만 원인 근거가 부족하면 inconclusive, 관련 없음이면 no_effect.

## 차트
- `make_chart(line)`: 상위 센서의 **구간별 평균 수율** (x=센서 구간 중앙값, y=평균 수율) — 관계의 모양을 보여 준다.
- 센서가 여러 개면 `make_chart(bar)`: 센서별 |ρ| 비교 (x=센서, y=spearman_rho).

## 결과 구성
- 결론: 관련이 큰 센서(방향 포함)와 크기, 원인 여부는 별도 판단이 필요한지
- 핵심 수치: 센서별 ρ·p·n 상위 3개, 챔버별로 나눈 ρ
- 근거: 계산 방법, 그룹 분리 결과, 센서 의미 [doc_id]
- 가정과 한계: 상관≠인과, 웨이퍼 요약값(mean) 기준, 기간
- `save_analysis`: type=correlation, verdict, root_cause(특정했을 때), thresholds는 비움

## 흔한 함정
- 서로 다른 레시피·제품이 섞이면 기준값이 달라 가짜 상관이 생긴다 → 제품별로도 확인.
- 이상치 몇 개가 Pearson을 끌어당긴다 → Spearman을 우선 본다.
- 센서끼리 서로 상관이 높으면(예: 같은 RF 계통) 대표 하나만 말하고 나머지는 "함께 움직임"으로 적는다.
