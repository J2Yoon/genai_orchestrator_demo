---
name: defect_pattern
description: 결함 유형별 비중(Pareto), 웨이퍼 맵 공간 패턴, 특정 결함이 늘어난 원인을 본다 ("결함 Pareto", "스크래치가 왜 많았나", "엣지 불량")
---

# 결함 Pareto / 웨이퍼 맵 패턴

## 언제 쓰는가 / 쓰지 않는가
- 쓴다: 결함 유형 분포, 특정 결함 유형 증가의 원인, 공간 패턴(EDGE/CENTER/LINE) 판단.
- 쓰지 않는다: 결함과 무관한 수율 원인 → `root_cause_commonality`.

## 근거 문서
- `search_docs("결함 분류 Wafer Map 패턴 판별 기준")` → GUIDE-DEF-001 (유형, 검사 시점, 패턴 기준: EDGE r≥120mm 밀도 3배, LINE 직선 정렬)
- 증상별 원인: TS-YLD-001 (Scratch → CMP 패드 등), 설비 매뉴얼

## DB에 요청할 데이터
- Pareto: "기간 X~Y에 공정 S를 진행한 웨이퍼의 검사 시점(inspect_step) T 결함을 유형(class_code)별 개수로" — 집계 1회로 충분
- 패턴·원인: "기간 X~Y 결함 유형 K의 웨이퍼별 개수와, 그 웨이퍼들이 직전 공정에서 거친 설비·챔버·track_in" / 필요하면 "좌표(x_mm, y_mm)"
- 기저 수준 비교를 위해 **문제 기간 앞의 정상 기간도** 포함한다.

## 계산 (run_python)
```python
d = load(DATA_ID)
p = d.groupby("class_code")["cnt"].sum().sort_values(ascending=False)
print(pd.DataFrame({"count": p, "pct": (100 * p / p.sum()).round(2), "cum_pct": (100 * p.cumsum() / p.sum()).round(2)}))
# 공간 패턴 (좌표가 있을 때)
d["r"] = (d["x_mm"] ** 2 + d["y_mm"] ** 2) ** 0.5
print((d["r"] >= 120).mean().round(3))      # 엣지 비율 — 면적 비율(약 36%)과 비교
# 원인 설비: 결함 웨이퍼의 직전 공정 설비별 비율 → 정상 기간과 비교
```

## 판정
- Pareto 질문: 순위·비율이 결론. verdict는 원인을 특정했을 때만 cause_found, 분포만 보고하면 inconclusive.
- 특정 결함 증가의 원인: 결함 웨이퍼가 한 설비에 편중 + 그 설비 센서·이벤트·부품 교체 시점이 맞으면 cause_found (root_cause에 공정·설비·챔버).

## 차트
- Pareto: `make_chart(bar)` — x=결함 유형(개수 내림차순), y=[개수], unit=ea.
- 특정 결함 증가: `make_chart(line)` — x=날짜, y=[그 결함 유형의 일별 개수(또는 웨이퍼당 개수)], 기저 수준을 reference_lines로.

## 결과 구성
- 결론 / 핵심 수치(유형별 개수·비율, 기저 대비 증가) / 근거(패턴 판정 기준, [doc_id]) / 가정과 한계(검사 시점, 기간)
- `save_analysis`: type=defect_pattern, verdict, root_cause(특정했을 때), defect_signature={class, map_pattern}

## 흔한 함정
- 결함 개수는 검사 시점(inspect_step)별로 다르다 — 질문의 검사 시점을 지킨다.
- 정상 웨이퍼도 기저 결함이 있다(웨이퍼당 약 7개) — 증가 여부는 기저와 비교해서 말한다.
- 결함 수치는 DB에서 받은 값 그대로 보고한다.
