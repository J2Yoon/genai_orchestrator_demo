---
doc_id: STD-PM-001
title: 설비 예방정비(PM) 기준
category: maintenance
revision: 4.0
updated: 2026-01-15
---

# 설비 예방정비(PM) 기준

| 설비 유형 | PM 항목 | 주기 | PM 후 조치 |
|---|---|---|---|
| ETCH | 챔버 Wet Clean, 엣지 링 점검 | 2주 | 더미 5장 Seasoning |
| ETCH | RF 매처 점검 | 3개월 또는 반사전력 이상 시 | RF 캘리브레이션 |
| CVD | Showerhead Clean | 2주 | 더미 3장 |
| CMP | 패드 교체 | 1,500장 또는 2주 | Break-in 3장 |
| PHOTO | 렌즈 캘리브레이션 | 1개월 | 오버레이 확인 |
| PVD | 타겟 교체 | 수명(kWh) 기준 | Burn-in |

## PM 지연 시 위험
- ETCH: 챔버 내벽 폴리머 누적으로 PM 주기 말기(10~14일 차)에 반사전력 상승, Particle 증가 위험.
- CMP: 패드 수명 초과 시 Scratch.

## 기록
- PM, 부품 교체, 알람은 `equipment_event`에 기록된다.
