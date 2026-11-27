---
name: root_cause_commonality
description: 수율 하락·불량 증가의 원인 설비·챔버를 찾는다 ("왜 떨어졌나", "원인 분석", "떨어진 구간과 원인")
---

# 원인 분석 — 공통성(Commonality) 분석

## 언제 쓰는가 / 쓰지 않는가
- 쓴다: 기간 수율 하락, 특정 결함 증가의 **원인 설비·챔버·공정**을 찾을 때.
- 쓰지 않는다: 특정 알람·PM의 영향 여부만 묻는 질문 → `event_impact`. 인터록 기준값만 묻는 질문 → `sensor_threshold`.

## 근거 문서
- `search_docs("공통성 분석 저수율 정의 카이제곱")` → SOP-YLD-002 (절차·판정 기준)
- 원인 후보가 나오면 그 증상으로 `search_docs` (예: 결함 유형 + 센서 이름) → TS-YLD-001, 설비 매뉴얼
- **근거로 쓰는 기준**: 검색 결과에 `[구판 — 대체됨]`이 붙은 문서는 근거로 쓰지 않는다(최신판 기준만). `[비공식 메모]`(교대 인수인계 메모)는
  추측·잡담이 섞여 있으니 **조회·계산한 데이터로 확인된 내용만** 근거로 쓰고, 확인 안 된 추측(예: "다른 설비 탓")은 쓰지 않는다

## DB에 요청할 데이터 (호출 수를 아끼기 위해 한 번에 넓게)
1. **웨이퍼 단위 수율 + 공정 이력(피벗)**: "기간 X~Y에 투입된 웨이퍼별로 제품, 수율(yield_pct), good_die, total_die, 그리고 공정별 설비·챔버를 열로(ETCH_GATE_eqp, ETCH_GATE_chamber, CVD_ILD_eqp, … 웨이퍼 1행), ETCH_GATE track_in 포함"
   - 한 행 = 한 웨이퍼. 공정이 6개라 피벗하지 않으면 행이 6배로 늘어 느리고 계산도 번거롭다.
   - 비교를 위해 **문제 기간보다 앞의 정상 기간도 포함**해서 요청한다(예: 질문 기간이 7일이면 그 앞 1주 포함).
2. 원인 후보 챔버가 나오면: "그 설비의 챔버별·웨이퍼별 FDC 센서 요약값(mean) — 해당 공정의 전 센서, 같은 기간" (같은 설비의 다른 챔버와 비교하기 위해)
3. 근거 보강 (**결함 시그니처는 꼭 확인**한다 — 센서 이상이 실제 불량으로 이어졌다는 연결 고리다):
   "그 설비의 챔버별 결함 유형별 개수와 엣지(반경 120mm 이상) 결함 수, 날짜별 — 그 공정 직후 검사 기준" (집계로 요청)
   필요하면 "그 설비의 알람·PM 이력"
- 보통 DB 3번(이력+수율 / 센서 / 결함)이면 판정에 충분하다. 계산은 2~3번의 run_python으로 묶는다.
- **요약으로 좁히고 원시로 확인**: 원시 센서 시계열(공정 중 초 단위 값)은 요약값으로 원인 챔버와 불량 웨이퍼를 찾은 **뒤에만**,
  그 웨이퍼 몇 장(불량·정상 비교)의 ID를 지정해 요청한다. 범위 없이 원시 데이터를 요청하면 DB agent가 범위를 되묻는다.

## 계산 (run_python)
```python
df = load(DATA_ID)                      # 웨이퍼 1행
base = {"D1X-8G": 91.5, "N2Y-512": 89.0}   # 제품 기준선 (SOP: 제품별로 다름) — 데이터에서 정상 기간 평균으로 확인해도 된다
df["bad"] = df["yield_pct"] <= df["product_id"].map(base) - 5
for step in ["ETCH_GATE", "CVD_ILD", "CMP_ILD", "PHOTO_GATE", "IMPLANT_SD", "METAL_DEP"]:
    key = [f"{step}_eqp", f"{step}_chamber"]
    g = df.groupby(key).agg(wafers=("bad", "size"), bad_rate=("bad", "mean"))
    g["yield_pct"] = die_yield(df, key)          # 그룹 수율은 die 합계
    print(step); print(g.sort_values("bad_rate", ascending=False).head(3).round(3))
# 가장 편중된 조합에 대해 2x2 카이제곱
sel = (df["ETCH_GATE_eqp"] == "후보설비") & (df["ETCH_GATE_chamber"] == "후보챔버")
print(stats.chi2_contingency(pd.crosstab(sel, df["bad"])).pvalue)
# 시작 시점: 후보 조합의 일별 수율 (track_in 날짜 기준)
df["day"] = df["ETCH_GATE_track_in"].str[:10]
print(die_yield(df[sel], "day"))
# 문제 기간(질문 기간 전체) 후보 조합 vs 같은 설비 다른 챔버 수율
q = df["day"].between("질문시작일", "질문종료일")
print(die_yield(df[q & sel]), die_yield(df[q & ~sel]))
```
- 보고하는 수율(설비·챔버·기간·일별)은 **전부 `die_yield`(die 합계, SOP)**로 낸다. `yield_pct.mean()`은 쓰지 않는다 — DB agent·SOP와 숫자가 달라진다(B32).
- 문제 기간 수율은 시작 시점(onset)부터가 아니라 **질문한 기간 전체** 기준으로 보고한다. onset 이후 값이 필요하면 따로 표기.

## 판정 (SOP + Troubleshooting 원칙)
- 아래 중 **3개 이상**이 맞으면 `verdict = cause_found`, root_cause에 (공정, 설비, 챔버):
  1. 공통성: 불량 웨이퍼가 한 (설비, 챔버)에 편중 (예: 불량의 70% 이상, 수율 차 -5%p 이하, p < 0.01)
  2. 같은 설비 **다른 챔버**는 정상 (챔버 고유 문제)
  3. 센서: 그 챔버의 특정 센서가 이상 시작 시점부터 평소 산포를 벗어남 (스펙 안이어도)
  4. 결함 시그니처(유형·맵 패턴)가 그 공정·센서로 설명됨
  5. 이벤트(알람·PM)가 시점과 맞음
- 2개 이하면 `inconclusive`, 차이가 산포 안이면 `no_effect`.
- **onset**: 후보 조합의 일별 수율이 처음으로 기준선 -5%p 아래로 내려간 날(또는 센서가 정상 산포를 벗어난 첫날).

## 차트
- `make_chart(line)`: **원인 챔버 vs 같은 설비 다른 챔버의 일별 수율** (x=날짜, y=[원인 챔버, 비교 챔버], unit=%) — 언제부터 갈라졌는지 보여 준다.
- 센서 이상을 근거로 들었다면 두 번째로 `make_chart(line)`: **같은 두 챔버의 그 센서 일별 평균** (unit=센서 단위).
- 준비: run_python에서 `pivot_table(index="day", columns="chamber", values=...)`로 넓은 형식을 만들어 save().

## 결과 구성
- 결론: 원인 (공정 / 설비 / 챔버 / 센서), 시작 시점
- 핵심 수치: 후보 챔버 vs 나머지 수율, 웨이퍼 수, 센서 정상 vs 이상 구간 값 — 차이(%p)·비율도 run_python에서 계산해 print한 값으로
- 근거: 위 1~5 중 맞은 항목 번호별로, 문서 인용 [doc_id]. **결함 유형(시그니처, 예: PARTICLE)은 항상 적는다** — 결함 데이터가 없었다면 "결함 데이터 없음"이라고 밝힌다
- 공정·설비·챔버·센서는 이름이 아니라 **ID**로 (예: 'ILD Oxide CVD' ✗ → CVD_ILD, CVD-01, CH-A, HEATER_TEMP). save_analysis가 ID가 아니면 돌려보낸다
- 가정과 한계: 저수율 정의, 사용한 기간, 인과는 통계·시점 기반 추정
- `save_analysis`: type=root_cause, verdict, root_cause(**sensor 포함** — 원인 센서가 아니면 "NONE"), onset, defect_signature, key_numbers. thresholds는 비워 두거나 sensor_threshold 절차로 따로 도출
- **최종 답은 저장한 기록을 문장으로 옮긴다** — 기록의 설비·챔버·원인 센서·결함 유형·시작일이 결론·근거에 모두 있어야 한다(코드가 대조해 빠지면 돌려보낸다)

## 흔한 함정
- 공통성만으로 원인 확정 금지 (같은 설비 다른 챔버, 센서, 시점 확인).
- **하락 구간이 여러 개면 구간마다 따로** 공통성을 계산한다. 한 구간의 결론을 다른 구간에 붙이지 않는다.
- **교락(confounding)**: 설비는 Lot 단위로 배정되므로, 같은 시기 같은 Lot들이 여러 공정에서 같은 설비 조합을 거친다.
  한 설비의 **두 챔버가 동시에** 나빠졌다면 그 설비가 아니라 그 Lot들이 거친 **다른 공정의 설비**가 원인일 수 있다 →
  그 구간의 불량 웨이퍼로 모든 공정의 (설비, 챔버) 편중을 다시 보고, 편중이 더 강한 공정을 고른다.
  결함 유형도 확인한다(검사 시점 inspect_step이 그 공정 직후인지).
- 제품이 섞이면 제품 기준선 차이를 감안 (NAND가 원래 낮다).
- 시점이 안 맞는 알람·PM은 원인에서 제외. 자동 해제 알람도 반복되면 근거.
- 문제 기간 데이터만 받으면 "언제부터"를 알 수 없다 → 앞쪽 정상 기간을 포함해 요청.
