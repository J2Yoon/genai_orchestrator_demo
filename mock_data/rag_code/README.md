# RAG용 사내 예시 설비 코드

codegen agent가 `search_docs`로 검색해 **구조·스타일 참고**로 쓰는 예시 코드입니다. 그대로 복사하는 정답 코드가 아닙니다.
(예: ETCH RF 반사전력 인터록을 만들 때 `cmp_pad_temp_interlock.hpp`의 구조를 따르되, 센서·임계치는 DB와 `analysis_id`에서 가져옴)

| doc_id | 파일 | 내용 | 참고 용도 |
|---|---|---|---|
| CODE-FAB-001 | `sensor_source.hpp` | `ISensorSource`, `CsvSensorSource` | 모든 생성 코드의 입력 계층 (그대로 재사용) |
| CODE-FAB-002 | `consecutive_judge.hpp` | 최근 N장 중 M장 판정 | HOLD 노이즈 필터 |
| CODE-FAB-003 | `ewma_drift_detector.hpp` | EWMA 드리프트 감지 | 스펙 내 점진 드리프트 감지 |
| CODE-FAB-004 | `cmp_pad_temp_interlock.hpp` | CMP 패드 온도 인터록 | **인터록 표준 구조 참고 구현** |
| CODE-FAB-005 | `cvd_spec_checker.cpp` | 레시피 스펙 검사 + CSV 재생 main | 재생 실행/요약 출력 패턴 |

사내 코드 규칙 (`fdc_interlock_policy.md` 5장과 동일):
- C++17, 네임스페이스 `fab`, 예외는 생성자 인자 검증에만.
- 설비 쓰기 API 직접 호출 금지. 판정 결과(enum)만 반환.
- 임계치·센서명은 하드코딩 금지 → 생성자 주입 또는 `sensors.generated.hpp`.
