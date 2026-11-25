---
name: event_impact
description: 특정 알람·PM·부품 교체가 수율에 영향을 줬는지 판단한다 ("이 알람이 수율에 영향을 줬나", "PM 후 좋아졌나")
---

# 이벤트 영향 분석

## 언제 쓰는가 / 쓰지 않는가
- 쓴다: 이름이 정해진 이벤트(설비·챔버·시각)의 영향 여부.
- 쓰지 않는다: 원인을 모르는 수율 하락 → `root_cause_commonality`.

## 근거 문서
- 그 설비 매뉴얼의 알람 표 (예: `search_docs("<알람 이름> 조치")`) — "자동 해제 시 영향 경미" 같은 기준
- TS-YLD-001 2장: 시점이 안 맞는 이벤트는 원인에서 제외

## DB에 요청할 데이터 (한 번에)
- "이벤트 시각 전후 각 3일(또는 문제 기간), 그 이벤트 설비가 담당하는 공정을 진행한 웨이퍼별 설비, 챔버, track_in, 제품, 수율(yield_pct), good_die, total_die" — 같은 공정의 **다른 설비·챔버도 포함**(대조군)
- 필요하면 "그 설비의 이벤트 이력(같은 기간)"

## 계산 (run_python)
```python
df = load(DATA_ID)
t0 = "YYYY-MM-DD HH:MM:SS"                       # 이벤트 시각
df["after"] = df["track_in"] >= t0
df["target"] = (df["eqp_id"] == "대상설비") & (df["chamber"] == "대상챔버")   # 챔버 미지정이면 설비 전체
g = df.groupby(["target", "after"])["yield_pct"].agg(["size", "std"]).round(2)
g["yield_pct"] = die_yield(df, ["target", "after"])          # 보고 수율은 die 합계
print(g)
# 이중 차분: (대상 후 - 대상 전) - (대조군 후 - 대조군 전)
m = die_yield(df, ["target", "after"])
did = (m[True, True] - m[True, False]) - (m[False, True] - m[False, False])
print("diff-in-diff:", round(did, 2))
print(stats.ttest_ind(df[df.target & df.after]["yield_pct"], df[df.target & ~df.after]["yield_pct"], equal_var=False))
```
- 검정(t-test)은 웨이퍼 단위 yield_pct로, **보고하는 수율 숫자는 `die_yield`**로 (SOP, B32).

## 판정
- 이벤트 후 대상의 변화가 대조군과 다르지 않거나(이중 차분이 산포 안, 예: |차이| < 2%p, p > 0.05) → `verdict = no_effect`.
- 대상만 뚜렷하게 나빠지고(이중 차분 -5%p 이하) 시점이 맞으면 → `cause_found`, root_cause에 (공정, 설비, 챔버).
- 데이터가 너무 적으면 `inconclusive`.
- **영향이 없다고 판단했으면 다른 원인을 찾아 나서지 않는다**(질문 범위 밖). 필요하면 "다른 원인 분석이 필요하면 별도 요청" 정도로 적는다.

## 차트
- `make_chart(bar)`: **이벤트 전·후 수율, 대상 vs 대조군** (x=['전','후'], y=[대상, 대조군], unit=%) — 대상만 달라졌는지 한눈에 보인다.
- 기간이 길면 `make_chart(line)`: 일별 수율(대상, 대조군)에 이벤트 시점을 x 라벨로 표시.

## 결과 구성
- 결론: 영향 있음/없음
- 핵심 수치: 대상 전·후 수율, 대조군 전·후 수율, 이중 차분, 웨이퍼 수
- 근거: 비교 방법, 매뉴얼의 알람 설명 [doc_id]
- 가정과 한계: 비교 창 길이, 제품 구성 차이
- `save_analysis`: type=event_impact, verdict, root_cause는 cause_found일 때만

## 흔한 함정
- 같은 기간 다른 원인(다른 챔버의 문제)이 수율을 끌어내리면 이벤트 탓으로 오해한다 → 대조군 필수.
- 알람은 설비 단위로 기록되기도 한다(챔버 확인).
