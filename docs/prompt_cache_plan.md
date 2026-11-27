# 프롬프트 캐싱 plan (2026-11-27)

## 0. 목적
매 LLM 호출마다 다시 보내는 긴 고정 부분(시스템 프롬프트·도구 설명·앞선 대화)을 캐시에서 읽게 한다.
기대: 응답 시간 단축(분석 agent는 한 요청에 LLM 10회 이상, 지금 274~369초로 한도 360초에 걸림), 비용 절감, 분당 입력 토큰 한도 여유.
답의 내용·품질은 달라지지 않는다(같은 입력을 싸고 빠르게).

## 1. 지금 상태
| 호출 | 위치 | 고정 부분 | 요청당 횟수 |
|---|---|---|---|
| Main 루프 | `main_agent/agent.py` create_agent | 시스템 프롬프트(날짜 표 포함 — 하루 동안 같음) + 도구 3개 설명 | 2~5 |
| DB SQL 루프 | `db_agent/agent.py` create_agent | 시스템 프롬프트(스키마·용어 사전) + 도구 5개 | 2~6 |
| DB 구조화 | `db_agent/structurer.py` 단발 | 프롬프트(스키마·용어 사전) | 1 |
| 분석 루프 | `analysis_agent/agent.py` create_agent | 시스템 프롬프트 + 도구 7개(skill 목록 포함) | 8~15 |
| 분석 계획 | `analysis_agent/planner.py` 단발 | 프롬프트(skill 목록) | 1 |
| 코드 생성 | `codegen_agent/llm.py` 단발 | 단계별 프롬프트 | 2~4 |
- 캐싱 표시(`cache_control`)가 어디에도 없다. 캐시 토큰 수도 로그에 없다.
- 설치된 `langchain-anthropic 1.7`에 `AnthropicPromptCachingMiddleware`가 있다 — 시스템 메시지·도구 목록 끝과 대화 끝에 캐시 표시를 붙여 준다.

## 2. 바꾸는 것
1. **공통 도우미 `contracts/llm_cache.py`**
   - `enabled()` — 설정 `LLM_PROMPT_CACHE` (기본 1, 0이면 끔)
   - `agent_middleware()` → 켜져 있으면 `[AnthropicPromptCachingMiddleware(ttl="5m", unsupported_model_behavior="ignore")]`, 꺼져 있으면 `[]`
     (ignore: 테스트의 가짜 모델·다른 모델에서 경고·오류 없이 건너뜀)
   - `system_message(text, real_model)` → 단발 호출용. 실제 모델일 때만 시스템 메시지 블록에 `cache_control`을 붙인다
   - `cache_tokens(usage)` → `(읽음, 새로 씀)` — LangChain `usage_metadata.input_token_details.cache_read / cache_creation`
2. **루프 agent 3곳**: `middleware=[tool_hook_middleware(…), *agent_middleware()]`
3. **단발 호출 3곳**(구조화·계획·코드 생성): 시스템 메시지를 `system_message(...)`로
4. **로그**: 분석·DB·코드 생성 요약 로그와 Main 요약에 `cache_read_tokens`, `cache_write_tokens` 추가 (효과를 숫자로 보기 위해. 4번 과제 "추적 보기"가 이 값을 쓴다)
5. `.env.example`에 `LLM_PROMPT_CACHE` 설명

## 3. 캐시가 맞으려면 (확인할 것)
- 프롬프트 앞부분이 호출마다 **글자 하나까지 같아야** 한다.
  - 시스템 프롬프트에 요청마다 달라지는 값(추적 번호·시각·사용자)이 들어가는지 확인 — 있으면 사용자 메시지 쪽으로 옮긴다
  - 날짜 표는 하루 동안 같으므로 그대로 둔다(평가는 날짜 고정)
  - 용어 사전·스키마를 프롬프트에 넣을 때 순서가 매번 같은지(딕셔너리·집합 순회)
- 모델마다 캐시가 되는 최소 길이가 있다. 짧은 프롬프트(계획·코드 생성 일부)는 표시해도 캐시되지 않는다 — 오류는 아니고 효과만 없음. 로그의 `cache_read_tokens`로 확인
- 유지 시간 5분: 같은 agent가 5분 안에 다시 불리면 읽힘. 한 요청 안의 연속 호출은 항상 해당

## 4. 하지 않는 것
- 1시간 유지(`ttl="1h"`): 쓰기 비용이 더 높다. 데모 사용 패턴에서는 5분으로 충분
- 답 자체를 저장해 재사용하는 것(결과 캐시)은 별개 과제

## 5. 바꾸는 파일
- 새: `contracts/llm_cache.py`, `tests/test_llm_cache.py`
- `agents/{main,db,analysis}_agent/agent.py`, `db_agent/structurer.py`, `analysis_agent/planner.py`, `codegen_agent/llm.py`
- 요약 로그: `analysis_agent/handler.py`, `db_agent/handler.py`, `codegen_agent/` 상태, `main_agent/server.py`
- `.env.example`, `apply_guide/03`(캐싱 항목: 사내 게이트웨이가 지원하는지 먼저 확인)

## 6. 테스트 (LLM 없음)
- 설정 켬/끔에 따라 미들웨어 목록이 달라진다
- 캐싱 미들웨어가 그래프 노드를 늘리지 않는다 (B34와 같은 검사)
- 가짜 모델로 agent를 돌려도 경고·오류 없이 동작한다 (기존 테스트 전체 통과)
- `system_message`: 실제 모델이면 블록에 cache_control, 가짜 모델이면 예전과 같은 문자열
- `cache_tokens`: usage 형태별(없음 / 읽음만 / 씀만)
- 시스템 프롬프트가 같은 날 두 번 만들면 **글자까지 같다** (Main·DB·분석)

## 7. 확인 (실제 LLM — 비용, 돌리기 전에 묻는다)
- 서버 재시작 후 같은 분석 질문 1회: 로그에서 2번째 LLM 호출부터 `cache_read_tokens > 0`인지
- 분석 1문항의 소요 시간을 캐싱 전 기록(P2 평균 약 310초)과 비교 — 1회라 참고용

### 확인 결과 (2026-11-27, 서버 재시작 후 질문 3개 연속)
| 질문 | agent | LLM 호출 | 입력 토큰 | 캐시에서 읽음 | 비율 |
|---|---|---|---|---|---|
| ① Lot 수율 (첫 요청) | Main | 2 | 15,982 | 7,904 | 49% |
| | DB | 3 | 30,171 | 10,233 | 34% |
| ② 제품 수율 (두 번째) | Main | 2 | 16,049 | 15,474 | 96% |
| | DB | 3 | 30,465 | 29,462 | 97% |
| ③ 수율 추이 분석 | Main | 2 | 17,163 | 15,487 | 90% |
| | 분석 | 14 | 160,702 | 141,552 | 88% |
| | DB (분석이 부름) | 3 | 31,238 | 29,565 | 95% |
- 첫 요청은 같은 요청 안의 두 번째 호출부터 읽히고, 5분 안의 다음 요청은 첫 호출부터 읽힌다 — 설계대로
- 분석 ③은 164초에 끝남. 다만 P2(원인 분석, 평균 약 310초)와 다른 질문이라 **시간이 얼마나 줄었는지는 이 확인으로 말할 수 없다**
- 이 확인에서 쓰기 토큰이 0으로 찍혔다 — 유지 시간을 지정하면 쓰기 토큰이 다른 이름(ephemeral_5m_input_tokens)으로 와서 놓친 것으로 보고 집계를 고침. 고친 뒤 실제 호출로 다시 확인하지는 않음
- 코드 생성 agent 로그에는 캐시 토큰을 아직 남기지 않는다

## 8. 위험
- 미들웨어가 메시지에 표시를 붙이는 방식이 대화 기억(체크포인터)에 저장되는 내용에 영향을 주는지 → 요청에만 붙이고 상태는 안 바꾸는 방식인지 테스트로 확인
- 사내 게이트웨이·다른 모델 제공자에서는 캐싱 표시가 거부될 수 있다 → 설정으로 끌 수 있게

## 9. 크기
코드·테스트 2~3시간
