# 분석 결론 스키마 plan (2026-11-27)

## 0. 목적
분석 agent의 답이 매번 같은 핵심 항목(원인 설비·챔버·**센서**·시작 시점·결함 유형·핵심 수율)을 빠짐없이 담게 한다.
P2 5회 중 원인 센서 언급 누락 3회, B33 결함 유형 누락 — "틀림"이 아니라 "빠뜨림" 실패를 구조로 막는 것.

## 1. 지금 상태 (이미 있는 것)
- `save_analysis` 도구 + `AnalysisRecord`(contracts/analysis_schema.py v1.2): type·verdict·period·root_cause(step·eqp_id·chamber)·onset·thresholds·defect_signature
  → 이미 "결론 스키마"의 절반은 있다. codegen·평가가 읽는다.
- 저장 시 코드 검사: ID 정규화(B37·B39), 이름이 조회 데이터에 있는지
- 최종 답(문장) 검사: 숫자 대조, 제목 4개, 결함 유형 언급(B33) → 어기면 한 번 고쳐 쓰게 함

## 2. 빈 곳
| # | 빈 곳 | 결과 |
|---|---|---|
| a | root_cause에 **센서 칸이 없음** (센서는 thresholds에만, 인터록 기준을 낼 때만 채움) | 원인 분석만 하면 원인 센서가 기록에도 답에도 없을 수 있음 → P2 실패 |
| b | 저장이 **강제가 아님** (도구 설명에 "반드시"만) | 저장 없이 끝나면 codegen이 받을 ID가 없음 |
| c | **답 문장과 기록을 대조하지 않음** | 기록엔 CH-B인데 답엔 CH-A, 또는 기록의 센서·결함이 답에 안 나와도 통과 |
| d | 핵심 수율(문제 vs 정상) 칸이 없음 | 답의 핵심 수치가 기록에 없어 Main·평가가 문장을 읽어야 함 |

## 3. 바꾸는 것
1. **스키마 확장 (계약 v1.3, 선택 필드만 추가 = 호환)**
   - `RootCause.sensor: str | None`, `RootCause.stat: str | None` (원인 센서와 통계, 예 RF_REFL_PWR / mean)
   - `AnalysisRecord.key_numbers: list[{label, value, unit}]` (예 "CH-B 수율" 78.12 %) — 값은 근거 숫자 대조(handler `number_mismatch`와 같은 규칙)
2. **저장 시 검사 추가** (`save_analysis_impl`)
   - verdict=cause_found 이고 type=root_cause 이면 root_cause·onset 필수. 센서 데이터를 조회했으면 sensor 필수
   - root_cause.sensor 도 ID 정규화 + 조회 데이터 이름 대조 (지금 thresholds와 같은 방식)
   - key_numbers 값이 근거에 없으면 실패 → 다시 저장
3. **최종 답 검사 추가** (handler 수리 단계, 지금 숫자·제목·결함 검사 옆에)
   - 원인 분석 skill인데 save_analysis가 없으면 → "저장하라" 수리 요청
   - 답 본문이 기록의 eqp_id·chamber(별칭 CH-B/B챔버 허용)·sensor·defect class·onset 을 담는지 → 빠지면 "기록의 X를 결론에 적어라"
   - 기존 `missing_defect`는 이 검사로 흡수(기록 기준이 더 정확)
4. **프롬프트·skill**: SAVE_ANALYSIS_DOC 예시에 sensor·key_numbers 추가, root_cause_commonality skill의 "결과 구성"에 "답은 저장한 기록을 문장으로 옮긴다" 한 줄
5. **문장은 지금처럼 LLM이 쓴다** — 코드 틀로 문장을 만들지는 않음(자연스러움 유지, 변경 범위 작게). 대신 3번 대조로 빠뜨림을 막는다

## 4. 평가 (결정 필요)
- `eval/analysis_grade.py` 센서 채점은 지금 "thresholds 또는 본문"에서 찾는다. root_cause.sensor를 추가해도 **채점기는 그대로 둔다**(본문에 없으면 여전히 실패 — 사용자가 보는 건 본문이므로)
  → 채점기를 바꾸지 않는 안을 기본으로 함. 바꾸려면 따로 승인
- 확인: 분석 P2 ×5 재평가 (센서 언급 3/5 → 목표 5/5), P1·D1 회귀 확인. 실제 LLM 호출 = 비용, 돌리기 전에 묻는다

## 5. 바꾸는 파일
- `contracts/analysis_schema.py` (v1.3), `AGENT_DESIGN.md` 5.3 스키마 표
- `agents/analysis_agent/tools.py` (저장 검사·도구 설명), `handler.py` (답-기록 대조), `ids.py` (sensor 정규화 재사용)
- `agents/analysis_agent/skills/root_cause_commonality.md`
- codegen: root_cause.sensor를 쓸지 확인만 (지금은 thresholds 사용 — 변경 없음 예정)
- `tests/analysis_agent/` 새 테스트, `docs/bug_log.md` (P2 센서 누락 B번호), `apply_guide/03` (구조화 결론 + 답-기록 대조 항목)

## 6. 테스트 (LLM 없음)
- 스키마: sensor·key_numbers 없는 옛 기록도 읽힘 (호환)
- 저장: cause_found인데 root_cause 없음 → 실패 / 조회 안 한 센서 → 실패 / key_numbers 근거 없음 → 실패
- 답 대조: 기록 CH-B·RF_REFL_PWR·PARTICLE, 답에 센서 없음 → 수리 요청 / 별칭(B챔버) 통과 / 저장 없음 → 수리 요청
- 기존 B33 테스트가 새 검사로도 통과

## 7. 위험
- 수리 요청이 늘어 분석 시간 증가(지금 360초 한도) → 수리는 지금처럼 한 번만, 검사 항목을 한 번에 묶어 요청
- 모델이 칸을 억지로 채움(근거 없는 센서) → 조회 데이터 이름 대조로 막음

## 8. 크기
반나절 (코드·테스트) + P2 재평가

## 9. 구현 결과 (2026-11-27, B45)
- 3번 1~4 구현 완료, 테스트 556개 통과 (새 테스트 `tests/analysis_agent/test_conclusion_schema.py` 8개)
- 계획과 달라진 점: 센서 조회 여부는 **DB 결과만** 본다(`AnalysisState.db_text`) — skill 문서 예시 센서(HEATER_TEMP)를 조회한 것으로 잡아 저장을 막던 문제를 구현 중 발견
- 기존 테스트 3개 입력 수정(시작일 추가, 기준값 테스트의 type=threshold) — 판정 기준은 그대로
- P2 ×5 재평가: **0/5 (이전 1/5), 센서 누락은 그대로** — agent가 센서 데이터를 조회하지 않으면 센서 칸 규칙이 걸리지 않는다. 기간 안에 하락 구간이 둘이라 결론 칸 하나에 앞 구간 원인을 넣는 경우도 나옴 (B45 상세)
- 남은 것: 원인 설비의 센서 조회 강제 여부, 원인 여러 개 처리(결론 칸 vs P2 기대값) 결정 / 저장 시 이름 대조가 skill·문서 예시 이름도 근거로 받는 기존 구멍(이번 범위 밖)
