---
doc_id: MAN-ETCH-001
title: Gate Etch 설비 운전 매뉴얼 (ETCH-01, ETCH-02)
category: equipment_manual
equipment: [ETCH-01, ETCH-02]
revision: 3.2
updated: 2026-06-10
---

# Gate Etch 설비 운전 매뉴얼

## 1. 설비 개요
- 대상: ETCH-01, ETCH-02 (용량결합 플라즈마(CCP) 방식, 2챔버: CH-A, CH-B)
- 공정: ETCH_GATE (Gate Poly 식각), 레시피 `RCP_ETCH_GATE_V3`
- Wafer는 Lot 단위로 설비에 배정되고, 설비 내에서는 슬롯 순서대로 CH-A/CH-B에 번갈아 투입된다.

## 2. 주요 센서와 정상 범위

| 센서 | 의미 | 단위 | Target | 스펙(LSL~USL) | 정상 산포(1σ) |
|---|---|---|---|---|---|
| RF_FWD_PWR | RF 정방향 전력 | W | 800 | 760~840 | 약 6 |
| RF_REFL_PWR | RF 반사전력 | W | 10 | 0~30 | 약 1.2 |
| CHAMBER_PRESS | 챔버 압력 | mTorr | 30 | 27~33 | 약 0.4 |
| ESC_TEMP | 정전척 온도 | degC | 60 | 57~63 | 약 0.5 |
| CF4_FLOW | CF4 유량 | sccm | 100 | 95~105 | 약 0.8 |

> 레시피 스펙(LSL/USL)은 **설비 보호와 공정 성립** 기준으로 넓게 잡혀 있다. 스펙 안이라도 평소 산포에서 크게 벗어나면 공정 품질에 영향을 줄 수 있으므로 FDC로 별도 관리한다 (`fdc_interlock_policy.md` 참고).

## 3. RF 매처(Matcher)
- RF 발생기와 챔버 사이 임피던스를 맞춰 반사전력을 최소화한다.
- 정상 상태에서 반사전력은 정방향 전력의 1~2% 수준(약 8~12W)이다.
- 반사전력이 점진적으로 상승하는 대표 원인:
  1. 챔버 내벽·상부 전극 폴리머 증착 누적 → 플라즈마 임피던스 변화
  2. 매처 커패시터 열화
  3. RF 케이블/커넥터 접촉 불량
- 반사전력이 높으면 플라즈마가 불안정해지고, 챔버 벽 증착물이 박리되어 **Particle**이 발생하기 쉽다. 특히 플라즈마 경계와 가까운 **Wafer 가장자리(Edge)** 에 집중되는 경향이 있다.

## 4. 알람
| 알람 | 조건 | 조치 |
|---|---|---|
| RF matcher reflected power warning | 순간 반사전력 > 30W 가 2초 이상 | 자동 해제. 하루 2회 이상 반복 시 설비 엔지니어 확인 |
| RF reflected power fault | 순간 반사전력 > 60W | 공정 중단, 설비 Down |
| He backside flow low | 후면 He 유량 < 기준 | 자동 해제 시 영향 경미. 반복 시 ESC 점검 |

## 5. 정비
- 정기 PM: 2주 주기 챔버 Wet Clean (`pm_standard.md`)
- PM 후 Seasoning: 더미 Wafer 5장 진행 후 양산 투입
