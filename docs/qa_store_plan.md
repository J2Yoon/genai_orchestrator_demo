# T3. 질의응답 기록 DB + 평가를 같은 DB로 — 개발 계획

> T2에서 👍/👎를 로그(14일 보관)에 남겼다. 그러면 오래된 평가는 질문·답과 함께 사라지고, 볼 때마다 로그를 trace로 이어 붙여야 한다.
> 회사 구조(질의응답을 DB에 모음)와 같게: **매 턴의 질문·답을 DB 표에 쌓고, 평가는 같은 DB에 trace 키로 붙인다.**

## 1. 저장소 — 데모는 SQLite, 회사는 **MySQL** (주소만 바꿔서)
- 회사에서는 이런 기록이 **MySQL**로 들어간다(2026-11-26 확인). 그래서 데모도 처음부터 MySQL로 옮기기 쉽게 만든다.
- **SQLAlchemy Core**로 표·쿼리를 쓴다 (새 의존성 `sqlalchemy>=2`). DB 종류는 접속 주소 하나로 정한다:
  - 데모: `QA_DB_URL` 없으면 `sqlite:///shared/qa.sqlite` (Fab 데이터 `fab.db`·대화 기억 `main_memory.sqlite`와 분리)
  - 회사: `QA_DB_URL=mysql+pymysql://사용자@호스트/DB?charset=utf8mb4` (+ `pymysql` 설치) — 코드 변경 없음
- 두 DB에서 다르게 동작하는 부분을 미리 맞춘다:
  | 항목 | SQLite | MySQL | 처리 |
  |---|---|---|---|
  | 덮어쓰기(upsert) | `ON CONFLICT DO UPDATE` | `ON DUPLICATE KEY UPDATE` | 모듈 안에서 DB 종류별로 (SQLAlchemy 방언별 insert) |
  | 긴 글(답 원문) | TEXT 제한 없음 | TEXT는 64KB | 답·단계 요약은 MySQL에서 `MEDIUMTEXT`(16MB) |
  | JSON 열 | 글자로 저장 | `JSON` 형식 | SQLAlchemy `JSON` 형식 — 둘 다 자동 |
  | 한글·이모지(👍) | 그대로 | `utf8mb4` 아니면 깨짐 | 접속 주소·표 문자셋 `utf8mb4` 명시 |
  | 키 길이 | 제한 없음 | 문자열 PK·인덱스는 길이 지정 필요 | trace_id `VARCHAR(80)`, user_id·session_id `VARCHAR(64)` |
  | 시각 | — | — | UTC 기준 `DATETIME` (시간대 혼동 방지) |
- **접근은 `contracts/qa_store.py` 한 곳만** — 진행·결과·취소와 같은 원칙
- 동시성: SQLAlchemy 연결 풀. SQLite는 WAL 모드(작업 스레드 여러 개가 동시에 써도 안전)
- 테스트는 SQLite로 돈다. MySQL에서 실제로 도는지는 데모에 MySQL이 없어 **확인하지 못한다** → apply_guide에 "처음 연결 때 표 만들기·upsert·한글 저장을 확인" 항목으로 남긴다

## 2. 표
### `qa_turn` — 질의응답 한 턴 = 한 행
| 열 | 내용 |
|---|---|
| trace_id (PK) | 요청 번호 — 진행·결과·취소·평가와 같은 키 |
| session_id, user_id, dept | 누가, 어느 대화에서 |
| question | 사용자 질문 원문 |
| answer | 최종 답 원문 |
| status | running / ok / error / recursion_limit / cancelled / lost |
| route | 거친 agent 순서 (JSON, 예: ["analysis"]) |
| steps | 하위 호출 요약 (JSON: agent·상태·걸린 시간·지시문 — 산출물 ID 포함) |
| limits, freshness | 답 머리(T1)의 확인할 점·기준 시점 (JSON) |
| llm_calls, input_tokens, output_tokens | 비용 |
| created_at, finished_at, elapsed_s | 시각 |

- **턴 시작 때 running으로 넣고, 끝날 때 갱신** → Main이 처리 중에 죽으면 running이 남는다 → Main 기동 시 lost로 바꾼다(M-4 결과 저장과 같은 처리)
- busy 안내(같은 세션 처리 중)는 턴이 아니므로 넣지 않는다(로그에는 남음)
- 평가 스크립트처럼 사용자 없이 부른 턴도 들어간다(user_id 비어 있음) — 운영 분석 때 거를 수 있게 그대로 둔다

### `qa_feedback` — 답변 평가 (T2를 여기로)
| 열 | 내용 |
|---|---|
| trace_id (PK, qa_turn 참조) | 어느 답인가 — 답 하나에 평가 하나(본인만 평가하므로) |
| user_id, rating(up/down), reasons(JSON), comment | 평가 내용 |
| created_at, updated_at | 다시 누르면 **덮어쓰기**(upsert) — "마지막 값"을 읽을 때 계산할 필요 없음 |

## 3. 바꾸는 곳
- `contracts/qa_store.py` (새): 표 만들기(처음 연결 때), `start_turn`·`finish_turn`·`mark_running_lost`, `set_feedback`·`get_feedback`, 조회(`turn`, `feedback_report_rows(since)`)
- Main `server.py`: 턴 시작 때 `start_turn`, 끝날 때 `finish_turn` (지금 요약 로그를 쓰는 자리 — 로그는 운영용으로 그대로 둔다), 기동 시 `mark_running_lost`
- `contracts/feedback.py`: 저장·읽기를 `qa_store`로 (검증·owner 확인·API는 그대로). owner는 `qa_turn.user_id` → 없으면 지금처럼 취소·결과 기록
- `eval/feedback_review.py`: 로그 잇기 대신 **DB 조회 한 번**(qa_turn JOIN qa_feedback). 기간 제한 없이 볼 수 있게 `--days 0` = 전체
- 화면·웹 API: **바뀌지 않음**
- 기존 T2 평가 로그: 데모라 옮기지 않는다(브라우저 확인용 1건뿐)

## 4. 보관·개인정보
- 질문·답 원문이 남는다 → 데모는 로컬 `shared/`(커밋 안 됨). 회사에서는 접근 통제되는 DB + 보관 기간 정책(예: 1년, 회사 규정에 따름)
- 이 DB를 읽는 길은 본인 확인을 거치는 API와 운영용 스크립트(`feedback_review`)뿐

## 5. 테스트
- start → finish: 행이 running → ok로, 답·경로·토큰·답 머리가 들어감
- 취소·오류 턴도 상태와 함께 기록, busy는 기록 안 됨
- 기동 정리: running → lost
- 평가: upsert(다시 누르면 덮어씀), owner 확인이 qa_turn 기준, qa_turn에 없는 trace는 404
- review: DB만으로 👎 목록(질문·답·경로·이유·의견)·경로별 비율 — **로그를 지워도** 나오는지
- 동시성: 작업 스레드 여러 개가 동시에 start/finish해도 깨지지 않음
- 기존 T2·M-4 테스트 통과(API 그대로)
- 브라우저: 조회 1건 → 👎 → `qa.sqlite`에 질문·답·평가가 한 번에 조회되는지, review 출력 (비용 작음)

## 5-1. 실험 (선택) — checkpoint 대신 질의응답 기록으로 대화 잇기
회사는 질문·답을 이미 MySQL에 모은다. LangGraph의 MySQL checkpointer는 공식이 아니다(커뮤니티 패키지). 그렇다면 **checkpoint 없이** 기록으로 대화를 이을 수 있는지 본다.
- 설정 `MAIN_MEMORY=qa` (기본 `checkpoint` = 지금 방식)
  - 매 턴: 그 세션의 최근 N턴(`MAIN_QA_TURNS`, 기본 6)을 `qa_turn`에서 읽어 **질문 + 최종 답**을 대화로 넣고, 이번 질문을 붙여 보낸다. 세션 메모(산출물 ID·직전 지시문)는 지금처럼.
  - checkpoint를 쓰지 않는다 → 끊긴 도구 호출 정리(B38)도 필요 없다.
  - 취소·오류·처리 중 사라진 턴은 넣지 않는다(답이 없거나 버린 턴).
- 비교 (실제 LLM, 같은 질문 순서를 두 모드로 — 실행 전 확인):
  1. "LT1120-02 Lot 수율 알려줘" → 2. "그 Lot 웨이퍼 수는?" (지칭 — 답에 있는 값)
  3. "ETCH-02 B챔버 알람 이력 보여줘" → 4. "그중 가장 최근 알람 시각은?" (답 표에 있는 값)
  5. "지난주 수율 떨어진 원인 분석해줘" → 6. "그 원인으로 인터록 기준값 분석해줘" (분석 ID를 이어 써야 함)
  - 볼 것: 후속 질문이 맞게 이어졌나 / 하위 호출 수 / 턴별 입력 토큰
- 결과로 회사 권고를 정한다: qa 모드로 충분하면 "MySQL 하나로, checkpoint 없이"

## 6. 이후 쓰임
- U8 대화 목록: `qa_turn`을 session_id·user_id로 읽으면 된다(본인 것만)
- 사용량·비용 집계, 느린 질문 찾기도 이 표 하나로

## 7. apply_guide 반영
- `03` "답변 평가" 행 수정: 로그가 아니라 **질의응답 저장소와 같은 DB에, trace 키로 upsert**
- `03`에 "질의응답 기록" 행 추가 — 턴 시작에 running, 끝에 갱신, 기동 시 lost. 접근 모듈 하나
- `docs/data_storage_design.md` 공유 DB 표 목록에 `qa_turn`·`qa_feedback` 추가, 그리고 **회사 DB가 MySQL**이라는 점 반영 — 지금 문서는 PostgreSQL을 추천하고 있다. 대화 기억(LangGraph checkpointer)은 공식 지원이 PostgreSQL·SQLite라 MySQL용은 별도 확인이 필요하다고 적는다

## 8. 크기
약 1일 (저장소·Main 연결 반나절, 평가 이전·review·테스트·확인 반나절)

## 9. 결과 (2026-11-26)
- 구현: `contracts/qa_store.py`(SQLAlchemy, `QA_DB_URL`, upsert 방언별, MEDIUMTEXT·utf8mb4, WAL), Main 턴 시작·끝 기록(실패해도 답은 나감)·기동 시 lost, `feedback.py` 저장을 `qa_feedback`으로, `feedback_review` DB 조회(`--days 0` 전체), 실험 모드 `MAIN_MEMORY=qa`(`get_stateless_agent`, 최근 6턴 질문+답)
- 의존성 `sqlalchemy>=2` 추가 (회사 MySQL은 `pymysql` 추가 설치)
- 테스트 `tests/test_qa_store.py` 10개(생명주기·lost·upsert·동시 쓰기 20개·답 있는 턴만·MySQL DDL·Main 기록·busy 제외·DB 장애에도 답·qa 모드 입력), `test_feedback.py` DB로 수정(로그를 지워도 review 나옴) — 전체 494 통과
- MySQL DDL 확인(실행은 못 함): `answer MEDIUMTEXT`, `CHARSET=utf8mb4`, `trace_id VARCHAR(80)`
- 브라우저(실제 LLM 조회 1건): `qa_turn`에 질문·답·사용자·부서·토큰(9,258)·시간이, 👎 후 `qa_feedback`에 이유·의견이 들어가고 review에 한 줄로 나옴
- **5-1 실험 결과 (2026-11-26, 실제 LLM, 같은 6개 질문, 모드마다 새 세션, proc01)**

  | 질문 | checkpoint | qa |
  |---|---|---|
  | 1 LT1120-02 Lot 수율 | ✅ 91.34% (11.6초, 입력 13,659) | ✅ 91.34% (10.3초, 13,663) |
  | 2 그 Lot 웨이퍼 수는? | ✅ 25매 — 다시 조회 안 함 (1.2초, 7,122) | ✅ 25장 — 다시 조회 안 함 (1.7초, 6,995) |
  | 3 ETCH-02 B챔버 알람 이력 | ✅ 3건 (16.3초, 14,935) | ✅ 3건 (20.3초, 14,556) |
  | 4 그중 가장 최근 알람 시각? | ✅ 11-21 16:05 (1.6초, 8,069) | ✅ 11-21 16:05 (1.4초, 7,462) |
  | 5 지난주 수율 떨어진 원인 분석 | ✅ 분석 실행, ETCH-02 CH-B (283초) | ❌ **분석하지 않고 되물음** "어떤 제품·공정·설비?" (2.9초) |
  | 6 그 원인으로 인터록 기준값 분석 | ✅ 앞 분석 ID를 지시문에 넣어 이어받음 (267초) | ❌ 앞 분석이 없어 다시 되물음 |

  - 지칭·표 속 값(2·4번)은 **두 모드 모두 맞게, 하위 호출 없이** 이어졌다. 입력 토큰은 qa가 조금 적다(후속 턴 −2~8%) — 대화가 길수록 차이가 커질 것(도구 결과 원문이 안 쌓이므로)
  - **5번에서 qa 모드만 되물었다** — 질문 자체는 앞 대화와 무관한 새 질문인데도. 원인은 아직 모른다: ① LLM 응답의 흔들림(1회 표본) ② 지난 턴이 도구 호출 없이 "질문 → 답" 글만으로 들어가 Main이 '도구 없이 답하는 대화'로 받아들였을 가능성. **반복 실행으로 재현 여부를 먼저 확인해야** 결론을 낼 수 있다
  - 6번은 5번의 결과라 qa 모드 실패는 5번에서 이어진 것 — 분석 ID 이어받기(qa 모드에서 세션 메모로 넘어가는지)는 아직 확인 못 함
  - 잠정 결론: **조회 위주의 후속 질문은 qa 방식으로 충분**. 분석 요청에서의 되물음은 재현 확인 전까지 결론 보류 → 회사 권고는 아직 "checkpoint 유지(또는 MySQL 커뮤니티 패키지)"를 기본으로
- **결정 (2026-11-26)**: 질의응답 기록·평가는 MySQL에 저장하는 형태로 확정(`QA_DB_URL`, `pip install -e ".[mysql]"`). 기본 대화 잇기는 checkpoint 유지,
  qa 모드 보완은 개선 항목으로 → `docs/improvement_roadmap.md` 20번
