---
name: yield_trend
description: 수율 추이·설비/챔버/제품 간 비교와 그 차이의 의미를 해석한다 ("비교해서 차이가 있나", "추이", "이상이 있었나")
---

# 수율 추이 / 비교

## 언제 쓰는가 / 쓰지 않는가
- 쓴다: 기간 추이, 설비·챔버·제품 간 비교, "이 기간에 이상이 있었나" 같은 점검.
- 쓰지 않는다: 이미 하락이 확인돼 원인을 찾는 질문 → `root_cause_commonality`.

## 근거 문서
- `search_docs("수율 계산 die 합계 저수율 정의")` → SOP-YLD-002 (die 합계, 제품 기준선 DRAM 약 91.5% / NAND 약 89%)

## DB에 요청할 데이터
- 집계로 충분하면 집계를 요청: "기간 X~Y 공정 S의 설비·챔버별(또는 일별·제품별) 수율(die 합계), 웨이퍼 수"
- 분포·유의성이 필요하면 웨이퍼 단위: "기간 X~Y 공정 S 웨이퍼별 설비, 챔버, 제품, track_in, 수율(yield_pct), good_die, total_die"

## 계산 (run_python)
```python
df = load(DATA_ID)
g = df.groupby(["eqp_id", "chamber"])["yield_pct"].agg(["size", "std"]).round(2)   # 웨이퍼 수·산포는 웨이퍼 단위
g["yield_pct"] = die_yield(df, ["eqp_id", "chamber"])                             # 보고 수율은 die 합계
print(g)
print(die_yield(df))                                                              # 전체 수율 (die 합계)
# 그룹 간 차이가 산포보다 큰가: 각 그룹 vs 나머지 t-test, 또는 일별로 나눠 언제부터 차이가 나는지
```

## 판정
- 비교 질문: 차이가 있는 그룹과 크기를 결론으로. 기간을 나눠 "언제부터"도 확인.
- "이상이 있었나" 점검: 모든 그룹이 제품 기준선 ±3%p 안이고 그룹 간 차이가 산포 안이면 `no_effect`(이상 없음). 하나라도 기준선 -5%p 이하면 그 그룹과 시점을 보고하고 원인은 `inconclusive`(원인 분석은 별도 요청).
- **없는 원인을 지어내지 않는다.** 데이터로 보이지 않으면 "이상 없음" 또는 "판단 불가"가 맞는 답이다.

## 차트
- 그룹 비교: `make_chart(bar)` — x=그룹(설비/챔버 또는 제품), y=[수율], unit=%.
- 추이: `make_chart(line)` — x=날짜, y=[그룹별 수율(최대 4개)], 제품 기준선을 reference_lines로.

## 결과 구성
- 결론 / 핵심 수치(그룹별 수율·웨이퍼 수, die 합계 기준이면 그렇게 표기) / 근거(비교 방법) / 가정과 한계(제품 구성, 기간)
- `save_analysis`: type=trend, verdict(no_effect / inconclusive / cause_found), 특정 그룹이 문제면 root_cause

## 흔한 함정
- 웨이퍼 수율 평균과 die 합계 수율은 다르다. 보고 수율은 항상 `die_yield`(die 합계). `yield_pct.mean()`으로 수율을 보고하지 않는다.
- 제품 비율이 그룹마다 다르면 제품별로 나눠 비교한다.
