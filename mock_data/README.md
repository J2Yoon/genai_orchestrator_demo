# mock_data — 반도체 불량 분석 데모 데이터

설계: [`../AGENT_DESIGN.md`](../AGENT_DESIGN.md)
기준일(오늘): **2026-11-24** / 데이터 기간: 2026-11-02 ~ 2026-11-23

| 폴더 | 내용 | 쓰는 agent |
|---|---|---|
| `db/` | 스키마(`schema.sql`), CSV 15개, 생성기, SQLite 적재 스크립트 | DB |
| `ontology/fab_ontology.yaml` | 용어 사전: 동의어, 센서·단위, 결함·Bin 코드, 쿼리 템플릿 | DB |
| `rag_docs/` | 설비 매뉴얼, 결함 분류, Troubleshooting, 수율 SOP, PM 기준, FDC 인터록 정책 (7개) | 분석, codegen |
| `rag_code/` | 사내 예시 C++ 코드 5개 (인터록 참고 구현 포함) | codegen |
| `codegen_templates/` | 고정 템플릿(CMake, 헤더, 구현, gtest, 재생 main), 금지 패턴 | codegen |
| `mock_responses/` | agent별 계약 형식 고정 응답 + 예시 `analysis_id` JSON | 각 agent 개발 시 상대 mock |
| `eval/` | 평가 질문 17개, 심어둔 시나리오 정답(`ground_truth.json`) | 평가 |

## DB 규모
제품 2 / Lot 84 / Wafer 2,100 / 공정 이력 12,600 / FDC 23,100 / 결함 24,449 / 수율 2,100 / Bin 8,626 / 설비 이벤트 17

## 심어둔 시나리오 (정답 — agent에 노출 금지)
- **S1 (주)**: ETCH-02 **CH-B** RF 반사전력이 11-16부터 상승 → Edge PARTICLE → 수율 하락 (CH-B 78.12% vs 타 챔버 90.91~91.28%, 지난주 11-16~11-22 / die 합계 기준). 센서값이 레시피 스펙(USL 30W) 안이라 기존 인터록으로 못 잡음 → "분석 → 인터록 코드 생성" 데모의 핵심.
- **S2 (부)**: CMP-01 패드 수명 말기(11-09~11-11) → 선형 SCRATCH, 패드 교체 후 정상화.
- **함정**: ETCH-01 He 알람, CVD-02 히터 알람은 수율 영향 없음.

## 재생성 / 적재
```powershell
powershell -ExecutionPolicy Bypass -File mock_data\db\generate_mock_db.ps1
```
```powershell
python mock_data\db\build_sqlite.py
```
- 생성기는 시드 42 고정이라 다시 돌려도 같은 데이터가 나옵니다.
- `build_sqlite.py`는 Python 표준 라이브러리만 사용 → `mock_data/db/fab.db` 생성 (생성 완료, 약 2.1만 Wafer 단위 행).
- 개발 도구: Python 3.12, GCC 16.2 (WinLibs, cppcheck·ninja 포함), CMake 4.4. `rag_code/` 예시는 `-std=c++17 -Wall -Wextra -Werror`로 컴파일 확인 완료.
- 생성기 스크립트는 한글 때문에 **UTF-8 BOM**으로 저장되어 있어야 Windows PowerShell 5.1에서 정상 동작합니다.
