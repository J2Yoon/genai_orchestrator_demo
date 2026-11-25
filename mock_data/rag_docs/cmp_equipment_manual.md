---
doc_id: MAN-CMP-001
title: ILD CMP 설비 운전 매뉴얼 (CMP-01, CMP-02)
category: equipment_manual
equipment: [CMP-01, CMP-02]
revision: 2.0
updated: 2026-03-22
---

# ILD CMP 설비 운전 매뉴얼

## 1. 설비 개요
- 대상: CMP-01, CMP-02 (단일 Platen, chamber 표기는 CH-A)
- 공정: CMP_ILD (층간 절연막 평탄화), 레시피 `RCP_CMP_ILD_V4`

## 2. 주요 센서

| 센서 | 의미 | 단위 | Target | 스펙 | 정상 산포(1σ) |
|---|---|---|---|---|---|
| DOWN_FORCE | 헤드 가압력 | psi | 3.0 | 2.7~3.3 | 약 0.04 |
| PAD_TEMP | 패드 표면 온도 | degC | 45 | 41~49 | 약 0.6 |
| SLURRY_FLOW | 슬러리 유량 | ml/min | 200 | 185~215 | 약 2 |

## 3. 패드 수명
- 연마 패드 교체 주기: 약 1,500장 또는 2주 중 먼저 도래하는 시점.
- 수명 말기 징후: 패드 표면 Glazing → 마찰 증가 → **PAD_TEMP 상승(평소 대비 +2~3degC)**, 컨디셔너 효율 저하.
- 수명 말기 패드는 슬러리 응집 입자나 이물을 붙잡아 Wafer 표면에 **선형 Scratch**를 만든다.

## 4. 알람
| 알람 | 조건 | 조치 |
|---|---|---|
| Pad temperature high warning | PAD_TEMP > 48degC 순간 | 패드 상태 점검, 교체 검토 |
| Slurry flow low | SLURRY_FLOW < 185 | 공급 라인 점검 |

## 5. 정비
- 패드 교체 후 더미 Wafer 3장으로 Break-in 후 양산 투입.
