# T4. 중간 단계 실패 처리 — 오류 코드별 원인 표시 · 뒤 단계 막기 · 이어서 하기 (개발 계획)

> 예: Main → 분석(원인) → 분석(기준값, 안에서 DB 조회) → 코드 생성 에서 **기준값 분석이 실패**하면
> - 지금: 성공한 원인 분석은 답에 나오고, ⚠에 "분석: 오류로 끝나지 못했습니다"처럼 **원인 없이** 나온다
> - 바꾼 뒤: "**분석 → DB 조회 실패 · DB_TIMEOUT** — 쿼리가 30초 안에 끝나지 않음. 기간·대상을 좁혀 다시"처럼
>   **어느 단계가, 어떤 코드로, 왜** 실패했는지 + 사용자가 할 일. 뒤 단계(코드 생성)는 하지 않고, "기준값 분석 다시 시도" 버튼

## 1. 오류 코드 — 계약 1.9.0
`AgentResponse`에 선택 필드 추가 (기존 `error_kind`는 그대로 — Main의 처리 갈래용):
- `error_code: str | None` — 아래 표의 코드
- `error_http: int | None` — 원인이 HTTP 응답이면 상태 코드(501, 529 …)
- `caused_by: {agent, error_code, error_http} | None` — **하위 agent 실패 때문에 실패했으면 그 원인** (분석이 DB 때문에 실패 → DB의 코드가 따라 올라온다)

### 코드 표 (사용자에게 보이는 원인 · 할 일)
| 코드 | 언제 (어디서 정하나) | 화면 문구(원인) | 사용자 할 일 | 다시 시도 |
|---|---|---|---|---|
| `AGENT_DOWN` | 하위 agent에 연결 못 함 (client ConnectError) | "{agent} 서버에 연결하지 못했습니다" | 잠시 후 / 관리자 문의 | ○ |
| `AGENT_HTTP_{코드}` | 하위 agent가 HTTP 오류 응답 (client, 예: 500·501·502·503·504) | "{agent} 서버 오류 (HTTP {코드})" + 코드별 한 줄(501 미구현 기능, 502·504 중계 서버 문제, 503 일시 중단) | 잠시 후 / 관리자 문의 | ○ (501은 ✕) |
| `AGENT_TIMEOUT` | 하위 agent 응답 시간 초과 (client) · 마감 초과(M-7) | "{agent}가 시간 안에 끝나지 못했습니다" | 기간·대상을 좁혀 다시 | ○ |
| `BAD_CONTRACT` | 하위 응답이 계약 형식이 아님 (client) | "{agent} 응답 형식 오류" | 관리자 문의 | ✕ |
| `LLM_RATE_LIMIT` | LLM API 429 (서버 입구 · 예외 분류) | "AI 모델 사용량 한도 초과 (HTTP 429)" | 1~2분 뒤 다시 | ○ |
| `LLM_OVERLOADED` | LLM API 529 / 503 | "AI 모델이 일시적으로 혼잡합니다 (HTTP 529)" | 잠시 후 다시 | ○ |
| `LLM_SERVER` | LLM API 500·502·504 | "AI 모델 서버 오류 (HTTP {코드})" | 잠시 후 다시 | ○ |
| `LLM_AUTH` | LLM API 401·403 | "AI 모델 인증 오류 (API 키)" | 관리자 문의 | ✕ |
| `LLM_BAD_REQUEST` | LLM API 400·413 (입력이 너무 김 등) | "AI 모델 요청 오류 — 입력이 너무 길 수 있음" | 질문을 나눠서 | ✕ |
| `LLM_CONNECT` / `LLM_TIMEOUT` | LLM API 연결 실패·시간 초과 | "AI 모델에 연결하지 못했습니다" | 잠시 후 다시 | ○ |
| `DB_TIMEOUT` | DB 쿼리 시간 초과 (executor kind=timeout) | "DB 쿼리가 {N}초 안에 끝나지 않았습니다" | 기간·대상을 좁혀 다시 | ○ |
| `DB_SCOPE` | 원시 데이터 범위 조건 부족 (needs_scope) | "원시 데이터는 대상·기간을 좁혀야 조회됩니다" | 설비·웨이퍼·기간을 지정 | ✕ |
| `DB_ERROR` | 그 밖의 DB 오류 (syntax·no_such_* 를 고치지 못하고 끝남) | "DB 조회를 완료하지 못했습니다" | 질문을 바꿔서 | ○ |
| `NOT_ALLOWED` | 권한 거부 (error_kind=not_allowed) | "부서 권한이 없습니다" | 권한 문의 | ✕ |
| `RECURSION_LIMIT` | agent 단계 상한 | "처리 단계가 너무 많아 멈췄습니다" | 질문을 나눠서 | ○ |
| `INTERNAL` | 그 밖의 내부 예외 | "{agent} 내부 오류" (예외 이름만, 스택·내부 경로는 로그에만) | 관리자 문의 | ○ |

- 코드표는 `contracts/errors.py` 한 곳 — 화면 문구·할 일·다시 시도 가능 여부를 같이 둔다(코드 추가 = 표 한 줄)
- **원인 문구에 내부 정보(SQL, 파일 경로, API 키, 스택)를 넣지 않는다.** 상세는 로그·qa_turn.steps에(trace로 찾음)

### 코드를 정하는 곳
- `contracts/client.py`: 연결 실패·HTTP 상태·시간 초과·계약 위반 → `AGENT_*`, `error_http`
- `contracts/server.py`: handler 예외를 분류 — anthropic `APIStatusError.status_code`(429·529·5xx·401·400…), `APIConnectionError`, `APITimeoutError`, `GraphRecursionError`, `DeadlineExceeded` → 코드. 응답에 `error_code`가 없고 이번 요청 안에서 하위 호출이 실패했으면 **그 실패를 `caused_by`로** 붙인다(문맥에 마지막 하위 실패 기록)
- DB agent: 최종 실패가 timeout/needs_scope/db 오류면 `DB_*`
- Main도 자기 LLM 오류를 같은 표로 분류 (`LLM_*`)

## 2. 화면 — ⚠ 확인할 점에 원인 · 할 일
- T1의 `limits` 문장을 코드표로 만든다: "**{단계}: {원인}** ({코드}) — {할 일}"
  - 원인이 하위 agent면 경로를 보인다: "분석 → DB 조회: DB 쿼리가 30초 안에 끝나지 않았습니다 (DB_TIMEOUT) — 기간·대상을 좁혀 다시"
- 코드·HTTP 상태는 작은 글씨로(문의할 때 쓰도록), trace 번호는 지금처럼 답 아래에

## 3. 뒤 단계 막기 — 코드로
- Main 호출 도구(`agents/main_agent/tools.py`): **이번 요청 안에서** 분석이 실패한 뒤 `call_codegen_agent`를 부르면 실행하지 않고
  "[차단] 앞 단계(분석)가 실패해 코드를 만들지 않았다. 지금까지의 결과와 실패 사유로 답하라" (Step 상태 blocked)
  - 앞 턴에서 성공한 분석 ID로 코드를 만드는 **정상적인 후속 요청은 막지 않는다** (이번 요청 안의 실패만 본다)
- 프롬프트 규칙("부분 실패면 성공한 것 전달 + 실패 사유")은 그대로, 사유는 코드표 문구를 쓰라고 한 줄 추가

## 4. 이어서 하기 — 추천 버튼
- 다시 시도 가능한 실패(표의 ○)가 있으면 추천 버튼: "**{단계} 다시 시도**" — 성공한 앞 결과(분석 ID)를 이어받는 지시문으로(처음부터 다시 하지 않음)
- 다시 시도 불가(✕)면 버튼 대신 할 일만(예: "설비·기간을 지정해 주세요" → 입력창 채우기)

## 5. 바꾸는 파일
- `contracts/errors.py`(새, 코드표), `contracts/schemas.py`(1.9.0), `contracts/client.py`, `contracts/server.py`, `contracts/context.py`(마지막 하위 실패)
- `agents/db_agent/handler.py`·`tools.py`(DB_* 코드), `agents/main_agent/tools.py`(뒤 단계 막기·Step에 코드), `notes.py`(limits 문구), `suggest.py`(다시 시도 버튼), `prompts.py`(한 줄), `server.py`(Main 자기 LLM 오류 분류)
- `AGENT_DESIGN.md` 계약, `docs/bug_log.md`(필요 시), `apply_guide/03` 주의점
- 테스트 `tests/test_failure_codes.py`

## 6. 테스트 (LLM 없이 가짜 응답·가짜 서버)
- client: 연결 실패 → AGENT_DOWN / 가짜 서버 501·503 → AGENT_HTTP_501·503 + error_http / 시간 초과 → AGENT_TIMEOUT / 형식 위반 → BAD_CONTRACT
- server: 가짜 handler가 anthropic 429·529·500·401·400 예외 → 각 LLM_* / 재귀 상한 / 마감 / 기타 예외 → INTERNAL(메시지에 스택 없음)
- caused_by: 분석 handler 안에서 DB 호출이 DB_TIMEOUT으로 실패 → 분석 응답의 caused_by = {db, DB_TIMEOUT}
- Main: 분석 실패 후 코드 생성 호출 → blocked / 앞 턴 분석 ID로 코드 생성 → 막지 않음
- limits 문구: 경로·코드·할 일 / 다시 시도 버튼은 ○만
- 브라우저(비용 작음): DB agent만 멈춘 상태에서 조회 → "데이터 조회: DB 서버에 연결하지 못했습니다 (AGENT_DOWN)" 표시

## 7. 크기
1일 (코드표·client·server 반나절, Main·화면·테스트 반나절)

## 8. 결과 (2026-11-26)
- 구현: `contracts/errors.py`(코드표 + 예외 분류 + 문구), 계약 1.9.0(`error_code`·`error_http`·`caused_by`), client(HTTP 상태·연결·시간 초과·계약 위반 → 코드, 하위 실패 기록), server(예외 분류, 하위 원인을 `caused_by`로 — 가장 아래 원인), DB 최종 실패 `DB_TIMEOUT`·`DB_SCOPE`·`DB_ERROR`, Main Step에 원인·코드 생성 차단(`BLOCKED`)·예산/호출 상한 코드(`BUDGET`·`CALL_LIMIT`)·Main 자기 LLM 오류, ⚠ 문구 "{단계}[ → 하위]: {원인} ({코드}) — {할 일}", 다시 시도 버튼(○만)·범위 부족은 입력창 채우기, 프롬프트 한 줄
- 계획과 다른 점: 코드표에 `BUDGET`·`CALL_LIMIT`·`BLOCKED` 추가(Main이 스스로 막은 경우), Main 실패 시 "같은 질문 다시 보내기" 버튼
- 테스트 `tests/test_failure_codes.py` 18개(HTTP 500~504, 연결·시간 초과·계약, LLM 429·529·503·500·401·400(감싸인 예외 포함), 재귀 상한, 하위 원인 전파, DB 코드, 문구, 코드 생성 차단/정상 후속 허용, 다시 시도 버튼) + T1 테스트 문구 갱신 — 전체 512 통과
- 브라우저(실제 LLM): DB agent만 멈추고 "LT1120-02 Lot 수율 알려줘" → ⚠ "데이터 조회: DB agent 서버에 연결하지 못했습니다 (AGENT_DOWN) — 잠시 후 다시 시도하고, 계속되면 관리자에게 문의하세요", 버튼 "데이터 조회 다시 시도"(12초)
- 확인 못 한 것: 실제 LLM API 429·529를 받는 경우(가짜 예외로만), 분석 → 코드 생성 흐름에서의 실제 차단(단위 테스트로만)
