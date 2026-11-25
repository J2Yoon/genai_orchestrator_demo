---
doc_id: GUIDE-DEF-001
title: 결함 분류 및 Wafer Map 패턴 가이드
category: defect_guide
revision: 1.4
updated: 2026-05-02
---

# 결함 분류 및 Wafer Map 패턴 가이드

## 1. 결함 유형 (class_code)

| 코드 | 이름 | 형태 | 주요 발생 공정 | 수율 킬러 비율 |
|---|---|---|---|---|
| PARTICLE | Particle | 0.1~1um 원형 이물 | Etch, CVD, 핸들링 | 0.45 |
| SCRATCH | Scratch | 수십~수백 um 선형 | CMP | 0.60 |
| RESIDUE | Etch Residue | 불규칙 잔류막 | Etch, 세정 | 0.30 |
| PATTERN_DEFECT | Pattern Defect | 패턴 브릿지/끊김 | Photo | 0.50 |
| VOID | Void | 막 내부 공극 | CVD 갭필 | 0.35 |

## 2. 검사 시점
- `ETCH_GATE` 후 검사: Photo·Etch 기인 결함이 주로 검출된다.
- `CMP_ILD` 후 검사: CVD·CMP 기인 결함이 주로 검출된다.
- 결함이 처음 검출된 검사 시점 **직전 공정들**이 원인 후보다.

## 3. Wafer Map 공간 패턴

| 패턴 | 판별 기준(300mm, 반경 150mm) | 의심 원인 |
|---|---|---|
| EDGE | r >= 120mm 영역에 결함 밀도가 평소 대비 3배 이상 | 플라즈마 경계 불안정, 챔버 벽 박리, 엣지 링 마모 |
| CENTER | r < 50mm 집중 | 가스 분사 불균일, 척 중앙 문제 |
| LINE | 결함이 하나의 직선 위에 정렬(선형 회귀 잔차 작음) | CMP Scratch, 핸들링 |
| CLUSTER | 국소 영역(지름 20mm 이내) 다수 | 국소 이물 낙하 |
| RANDOM | 특정 패턴 없음 | 기저 수준 결함 |

## 4. 해석 시 주의
- 정상 Wafer도 평균 약 7개 수준의 무작위 결함이 있다. 패턴 판정은 **평소 기저 수준과 비교**해서 한다.
- Bin 7(PARTICLE_RELATED_FAIL), Bin 8(SCRATCH_RELATED_FAIL) 증가는 각각 Particle, Scratch 결함과 수율 손실의 연결 근거로 쓸 수 있다.
