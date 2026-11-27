# 04 — agent끼리 주고받는 방식 (통신 계약)

이 문서는 참조 프로젝트(데모)에서 **데이터 종류와 상관없이 그대로 가져갈 수 있는 부분**이다.
Main(오케스트레이터)과 하위 agent가 무엇을 주고, 무엇을 받고, 실패하면 누가 무엇을 하는지를 적었다.
필드 이름은 코드와 같다 — 원본은 `contracts/schemas.py`, `contracts/client.py`, `contracts/server.py`, `contracts/errors.py`.
이 문서와 코드가 다르면 **코드가 맞다**. 다른 곳을 발견하면 문서를 고친다.

---

## 1. 누가 누구를 부르나

```
사용자 ─ 웹 화면 ─ Main ─┬─ DB agent        (데이터 조회)
                          ├─ 분석 agent ─── DB agent   (분석 중 필요한 데이터를 직접 요청)
                          └─ 코드 생성 agent            (분석 결과 ID를 받아 산출물 생성)
```

| 규칙 | 이유 |
|---|---|
| 사용자와 이야기하는 것은 Main뿐 | 하위 agent는 대화 기록을 모른다. 되묻기도 Main이 사용자에게 한다 |
| 하위 agent는 **지시문 하나**를 받아 **응답 하나**를 돌려준다 (무상태) | 요청이 끝나면 하위 agent에는 아무것도 남지 않는다. 다시 시도·교체가 쉽다 |
| 하위 agent끼리는 **아래 방향으로만** 부른다 (분석 → DB). 옆으로는 부르지 않는다 (분석 ↛ 코드 생성) | 흐름을 Main 한 곳에서 본다. 옆 호출이 생기면 순서·권한·시간 관리가 흩어진다 |
| agent 사이에 큰 데이터를 넘기지 않는다. **저장하고 ID만** 넘긴다 | LLM 컨텍스트에 원자료가 들어가지 않는다. 숫자가 문장을 거치며 바뀌지 않는다 |
| 호출 깊이는 최대 2 (`MAX_DEPTH`) — Main 0 → 분석 1 → DB 2 | 무한 호출 방지. 초과하면 서버가 거절한다 |

새 하위 agent를 붙일 때도 이 다섯 가지를 지킨다.

---

## 2. 요청 — `AgentRequest`

모든 하위 agent가 같은 형식을 받는다. `POST /v1/invoke`.

| 필드 | 뜻 | 누가 채우나 |
|---|---|---|
| `task` | 자연어 지시문. **그것만 읽고 일할 수 있게** 쓴다 ("그 설비" 같은 지칭어 금지, 대화 기록 금지) | 호출자 (Main의 LLM이 쓰고, 코드가 검사) |
| `trace_id` | 요청 하나의 추적 번호. Main이 만들고 끝까지 같은 값 | 코드 (자동 전파) |
| `depth` | 호출할 때마다 +1 | 코드 (자동) |
| `input_refs` | 앞 단계가 만든 결과의 ID 목록 (조회 결과 ID, 분석 기록 ID) | 호출자 |
| `user` | 요청한 사람 `{user_id, dept}`. 권한 검사용. 부서는 서버가 찾아 채운다(화면이 보낸 부서를 믿지 않는다) | 코드 (자동 전파) |
| `time_budget_s` | 호출자가 기다려 줄 **남은 초**. 절대 시각이 아니다(서버끼리 시계가 달라도 됨) | 코드 (자동) |
| `contract` | 보내는 쪽 계약 버전 (1.10). 받는 쪽이 MAJOR 불일치면 거절 (9번) | 코드 (자동) |

예:
```json
{
  "task": "2026-11-16 ~ 2026-11-22 제품별 수율 조회",
  "trace_id": "tr-8f3a2c1d",
  "depth": 1,
  "input_refs": [],
  "user": {"user_id": "proc01", "dept": "공정설계"},
  "time_budget_s": 57.0
}
```

### 호출하는 쪽이 지킬 것 — `contracts/client.py: call_agent`
- 직접 HTTP를 쓰지 말고 **항상 `call_agent(target, task, input_refs)`** 를 쓴다. trace_id·depth·user·남은 시간이 자동으로 실린다.
- 하위 agent에는 내 타임아웃보다 **3초 짧은** 시간을 준다. 하위가 먼저 멈춰서 끊긴 연결 대신 "시간 초과" 응답을 돌려준다.
- 내 남은 시간이 하위의 기본 타임아웃보다 짧으면 남은 시간만큼만 기다린다 (중첩 호출에서도).
- 연결 실패만 1회 다시 시도한다. **재시도는 이 계층 한 곳에서만** — 여러 계층이 각자 재시도하면 호출이 곱으로 늘어난다.
- 인프라 실패(연결 실패·타임아웃·HTTP 오류·형식 위반)는 **예외가 아니라 실패 응답**으로 바꿔 돌려준다. 호출한 코드는 예외 처리가 필요 없다.

### Main → DB 지시문은 세 칸 (`agents/main_agent/db_passthrough.py`)
```
[사용자 질문 — 원문]
그 설비 A챔버는?
[앞 질문 — 원문]
ETCH-02 B챔버 알람 이력 보여줘
[Main 해석]
ETCH-02 설비 A챔버 알람 이력 조회
```
- 원문 두 칸은 **코드가** 붙인다(LLM을 거치지 않음). Main의 LLM은 해석 한 문장만 쓴다.
- 받는 쪽 규칙: 무엇을 조회할지는 해석을 따른다 / 조건 값(기간 등)은 원문에 근거가 있어야 한다 / 어긋나면 원문이 이긴다.
- 해석에 사용자가 말하지 않은 기간을 넣거나, SQL·컬럼 이름을 쓰거나, 300자를 넘으면 **보내기 전에 코드가 막는다**.
- 이유: 오케스트레이터가 질문을 다시 쓰면 없던 조건이 붙고(B11), 원문만 보내면 생략된 후속 질문의 맥락을 잃는다(B44).

---

## 3. 응답 — `AgentResponse`

**HTTP는 항상 200.** 성공·실패는 본문의 `status`로 구분한다. (HTTP 오류는 서버 자체가 죽었을 때만 나온다.)

| 필드 | 뜻 |
|---|---|
| `status` | `"ok"` 또는 `"error"` |
| `result` | 사람이 읽는 답(요약). 큰 표는 넣지 않는다 |
| `artifacts` | 만든 산출물 목록 `[{kind, id, summary, uri, format, rows, bytes}]`. kind는 `result`(조회 결과 표) · `analysis`(분석 결론 기록) · `code` · `chart` |
| `trace_notes` | 판단 근거 `[{kind, text}]`. kind: 전달·해석·조건·데이터·시점·방법·출처·가정·검증. **LLM이 지어낸 설명이 아니라 실행 기록에서 코드가 만든다** |
| `error` | 실패 사유 문장 (사람용) |
| `error_kind` | 실패 **갈래** — 호출자가 다음에 무엇을 할지 결정 (아래 4번) |
| `missing` | 빠진 항목 목록 (`error_kind=missing_info`일 때) |
| `error_code` · `error_http` · `caused_by` | 실패 **원인** — 화면 안내용 (아래 5번) |
| `contract` | 응답한 쪽 계약 버전 (1.10) — 호출자가 대조 (9번) |

성공 예:
```json
{
  "status": "ok",
  "result": "[조건] 2026-11-16 ~ 2026-11-22, 제품별\n3행 …",
  "artifacts": [{"kind": "result", "id": "tr-8f3a2c1d-r1", "summary": "제품별 수율 3행", "format": "parquet", "rows": 3}],
  "trace_notes": [{"kind": "조건", "text": "기간 2026-11-16 ~ 2026-11-22"}, {"kind": "가정", "text": "수율 = 양품 die 합 / 전체 die 합"}]
}
```
실패 예 (정보 부족):
```json
{"status": "error", "error": "[정보 부족] 어떤 제품의 수율인지 필요합니다", "error_kind": "missing_info", "missing": ["제품"]}
```

### 받는 쪽(하위 agent)이 지킬 것 — `contracts/server.py: make_app`
- agent는 `handler(AgentRequest) -> AgentResponse` 함수 **하나만** 구현하고 `make_app(agent, handler)`로 감싼다. 아래는 감싸는 쪽이 해 준다:
  - 깊이 검사, 요청 문맥(trace_id·depth·user·마감) 설정, 진행 상태 시작/끝 알림
  - handler 밖으로 나온 예외 → `status=error, error_kind=system` 응답 (스택은 로그에만)
  - 취소된 요청의 결과는 버린다. 마감이 지나면 "시간 초과" 응답
  - 부서가 이 agent를 못 쓰면 LLM을 부르기 전에 거절
- 정보가 부족하면 추측하지 말고 `AgentResponse.fail(..., kind="missing_info", missing=[...])`
- `/health`와 모든 응답의 `contract` 칸에 계약 버전을 싣는다. 요청의 `contract`가 MAJOR가 다르면 해석하지 않고 `CONTRACT_MISMATCH`로 거절한다 (버전 없는 옛 호출자는 통과).

---

## 4. 실패 갈래(`error_kind`)별로 Main이 하는 일

| `error_kind` | 뜻 | Main의 행동 |
|---|---|---|
| `missing_info` | 지시문만으로는 일할 수 없다 | 대화 기억으로 채울 수 있으면 채워서 **한 번** 다시 부른다. 없으면 **사용자에게 되묻는다**. 실패 로그로 세지 않는다 |
| `not_allowed` | 권한 없음 · 금지된 요청 | 다시 시도하지 않는다. 정해진 안내 문장으로 답한다 (LLM이 사유를 지어내지 않게) |
| `system` | 서버·LLM·DB 오류, 시간 초과 | 받은 문장(원인·할 일)으로만 안내한다. 연결·서버 오류는 다시 부르지 않는다(재시도는 `call_agent`가 이미 했다). 범위를 좁히면 될 오류(시간 초과·조회 실패)만 지시문을 고쳐 한 번. 이 단계에 기대는 다음 단계는 실행하지 않는다(`BLOCKED`) |
| `cancelled` | 사용자가 취소 | 결과를 버리고 대화 기억에 "취소됨"만 남긴다 |

공통 규칙: 하위 agent가 끝내지 못한 일을 **Main이 대신 하지 않는다**(분석·코드를 직접 지어내지 않는다). 무엇이 안 됐는지 알린다. 다른 agent로 우회하지도 않는다. (`agents/main_agent/prompts.py` "전문 에이전트가 오류를 돌려줄 때")

LLM에게는 응답을 그대로 주지 않고 `format_for_llm()`으로 바꾼 문자열을 준다 — 머리말 `[정보 부족]` · `[처리 불가]` · `[시스템 오류]` · `[취소됨]` 을 보고 LLM이 다음 행동을 고른다. 성공이면 결과 뒤에 `[산출물 참조]` 목록(종류: ID)을 붙여 준다.

### 실패를 위로 전달할 때의 규칙 세 가지 (B47·B48, `docs/sub_failure_plan.md`)
1. **시스템 오류를 되묻기로 바꾸지 않는다.** 하위 호출이 시스템 오류로 끝났고 받은 데이터가 없으면, LLM이 "[정보 부족]"이라고 써도 응답은 `system`이다. **응답 종류는 LLM의 문장이 아니라 코드가 실패 기록으로 정한다** (`agents/analysis_agent/handler.py: build_response`). 그래야 원인(`caused_by`)이 위로 올라간다.
2. **LLM에 주는 실패 문장은 사용자용 문구로.** `format_for_llm(resp, agent)`는 시스템 오류면 오류 원문(`WinError …`, 예외 이름, 내부 주소) 대신 원인 코드표의 "원인 · 할 일"을 준다. LLM은 받은 문장을 답에 옮겨 적는다 — 원문을 주면 원문이 사용자에게 나간다. 원문은 `call` 로그에만.
3. **닿지 못한 호출은 같은 요청 안에서 다시 부르지 않는다.** 연결 실패의 재시도는 `call_agent`가 이미 1회 했다. agent의 LLM이 같은 호출을 되풀이하지 않게 도구가 막는다(데모에서 5번 되풀이했다). 시간 초과·조회 오류처럼 조건을 바꾸면 될 수 있는 것만 다시 시도를 허용한다.

---

## 5. 실패 원인 코드 (`error_code`) — `contracts/errors.py`

갈래(`error_kind`)는 "무엇을 할지", 코드는 "왜 실패했는지"다. 화면은 코드표에서 **원인 문장 · 사용자가 할 일 · 다시 시도 가능 여부**를 찾아 보여 준다.

| 묶음 | 코드 |
|---|---|
| 하위 agent | `AGENT_DOWN` `AGENT_HTTP`(+`error_http`) `AGENT_TIMEOUT` `BAD_CONTRACT` |
| LLM API | `LLM_RATE_LIMIT`(429) `LLM_OVERLOADED`(529·503) `LLM_SERVER` `LLM_AUTH` `LLM_BAD_REQUEST` `LLM_CONNECT` `LLM_TIMEOUT` |
| 데이터 | `DB_TIMEOUT` `DB_SCOPE` `DB_ERROR` |
| Main이 실행 전에 막음 | `BLOCKED` `TASK_REJECTED` `BUDGET` `CALL_LIMIT` |
| 기타 | `NOT_ALLOWED` `RECURSION_LIMIT` `INTERNAL` |

- `caused_by`: 분석이 DB 때문에 실패하면 `{agent: "db", error_code: "DB_TIMEOUT"}`처럼 **가장 아래 원인**이 위로 따라 올라온다.
- 원인 문장에 SQL·파일 경로·키·스택을 넣지 않는다. 상세는 로그에서 `trace_id`로 찾는다.
- 회사에서 코드를 추가할 때는 표에 한 줄 추가한다. LLM 예외 분류(`classify_exception`)는 쓰는 LLM SDK에 맞게 고친다.

---

## 6. ID로 넘기기 — `contracts/store.py`

| 종류 | 만드는 agent | 읽는 agent | 내용 |
|---|---|---|---|
| `result` | DB | 분석, 화면 | 조회 결과 표 |
| `analysis` | 분석 | 코드 생성, Main, 평가 | 분석 결론 기록(JSON) — `contracts/analysis_schema.py` |
| `chart` | 분석 | 화면 | 차트 사양 |
| `code` | 코드 생성 | 화면 | 생성한 코드 묶음 |

- ID는 **코드가** 만든다(`trace_id` 기반). LLM이 ID를 지어내지 못하게, 받은 ID가 실제로 있는지 읽는 쪽이 확인한다.
- 저장·읽기는 store 함수로만 한다. 응답에는 위치(`uri`)를 실어 저장소가 바뀌어도(로컬 → 공유 저장소) 계약이 그대로다.
- 분석 결론 기록은 **분석 ↔ 다음 단계 사이의 계약**이다. 다음 agent가 문장을 해석하지 않고 칸에서 값을 꺼낸다. 칸은 회사 데이터에 맞게 다시 정한다 (`05_adapt_to_your_data.md`).

---

## 7. 옆으로 흐르는 것 (요청·응답에 실리지 않는 것)

| 무엇 | 파일 | 방식 |
|---|---|---|
| 요청 문맥 | `contracts/context.py` | trace_id·depth·user·마감을 contextvar로 들고 다닌다. agent 코드는 인자로 넘기지 않는다 |
| 진행 상태 | `contracts/progress.py` | 각 agent가 `progress.emit(...)`으로 남기고 화면이 `trace_id`로 읽는다. 사용자용 문장에 내부 이름(SQL·테이블)을 넣지 않는다 |
| 취소 | `contracts/cancel.py` | `trace_id`에 취소 표시 → 모든 agent가 확인 지점(`raise_if_cancelled`)에서 멈춘다. 마감도 같은 확인 지점을 쓴다 |
| 권한·감사 | `contracts/tool_hooks.py` | 도구 호출 전에 부서 규칙으로 판정, 모든 판정을 감사 로그에 |
| 로그 | `contracts/log_utils.py` | 모든 agent가 같은 형식(JSON 한 줄)으로, `trace_id`로 이어 본다 |

---

## 8. 화면 ↔ Main

| 주소 | 용도 |
|---|---|
| `POST /chat/submit` → 요청 번호 | 접수만 하고 바로 돌려준다 (긴 연결을 잡지 않는다 — 사내 프록시 대비) |
| 결과 조회 (화면 쪽 `/api/result/{trace_id}`) | 끝났으면 답 전체, 아니면 "진행 중". 새로고침해도 이어받는다 |
| `/api/progress/{trace_id}` | 진행 상태 |
| `/api/cancel/{trace_id}` | 취소 |
| `/api/feedback/{trace_id}` | 좋음/나쁨 |
| `POST /chat` | 끝날 때까지 기다리는 동기 방식 — 평가 스크립트용 |

Main의 답 형식: `{trace_id, answer, steps: [{agent, task, refs, status, output, artifacts, elapsed_ms}], artifacts}` — `steps`가 있어서 평가 채점기가 "어디로 보냈나, 무엇을 보냈나"를 규칙으로 채점할 수 있다.

---

## 9. 계약을 바꿀 때

- **선택 필드 추가만** 한다(기본값 있음). 그러면 옛 호출자·옛 agent가 그대로 동작한다.
- 필드를 빼거나 뜻을 바꾸지 않는다. 필요하면 새 필드를 만든다.
- 바꾸면 `CONTRACT_VERSION`을 올리고 주석에 한 줄 남긴다 (지금 1.10.0).
- 계약 코드는 모든 agent가 **같은 한 벌**을 쓴다(공통 패키지). agent마다 복사해 두면 어긋난다.

### 버전 규칙과 대조 — `contracts/compat.py` (1.10)
| 바뀐 것 | 올릴 자리 | 대조 결과 |
|---|---|---|
| 선택 필드 추가 | MINOR (1.9 → 1.10) | `warn` — 동작은 계속, 로그·Main `/health`에 표시 |
| 버그 수정·주석 | PATCH | `warn` |
| 필드 삭제·이름 변경·필수화·뜻 변경 | MAJOR (1 → 2) | `block` — 그 agent 호출을 막고 `CONTRACT_MISMATCH` |
| 상대가 버전을 안 보냄(1.10 이전) | — | `unknown` — 막지 않음 |

- 확인 시점: Main 기동 때 하위 `/health`를 한 번(꺼져 있으면 `down`, 막지 않음) + **매 응답의 `contract` 칸**. 응답은 형식 검사보다 버전을 먼저 본다 — MAJOR가 바뀌면 "형식 오류"가 아니라 원인이 분명한 "버전 불일치"로.
- 받는 쪽도 요청의 `contract`를 본다(양쪽 확인). 모르는 칸은 무시한다(pydantic 기본) — 새 MINOR의 선택 칸이 옛 agent를 깨지 않게. 이 성질을 테스트로 고정해 둘 것(`tests/contracts/test_compat.py`).
- Main `GET /health` → `agents: {db: {contract, verdict}, …}` 로 배포 어긋남을 한눈에.

## 9-1. agent마다 저장소가 다를 때 (회사 구성)
- `contracts/`를 **별도 패키지**(예: `fab-contracts`)로 빼서 각 저장소가 버전을 고정해 설치한다(`fab-contracts==1.10.*`). 복사 붙여넣기 금지 — 복사본은 조용히 어긋난다.
- **배포 순서:** 계약을 바꾸면 받는 쪽(하위 agent)을 먼저, 보내는 쪽(Main)을 나중에. MAJOR 변경은 하위 agent가 옛·새 MAJOR를 잠시 둘 다 받게 하거나 함께 배포한다.
- **분리 시 반드시 바꿀 것** — 데모는 한 호스트라 `shared/` 파일로 옆 정보를 주고받는다. 호스트가 나뉘면 아래가 **조용히** 동작을 멈춘다(오류 없이):

| 무엇 | 데모 | 나뉘면 생기는 일 | 바꿀 곳 |
|---|---|---|---|
| 취소·마감 표시 (`cancel.py`) | `shared/` 파일 | 하위 agent가 취소를 못 보고 끝까지 일함 | Redis·DB 등 공유 저장소 (마감은 요청의 남은 초라 영향 없음) |
| 진행 상태·흐름도 (`progress.py`) | `shared/progress`·`flow` 파일 | 화면에 하위 agent 진행이 안 보임 | 공유 저장소 또는 로그 수집기 |
| 결과 넘기기 (`store.py`) | 로컬 폴더 + `uri` | 다음 agent가 ID로 결과를 못 읽음 | S3·NAS 구현 (인터페이스는 그대로) |
| 로그·추적 보기 (`log_utils.py`) | 로컬 로그 파일 | 추적 보기가 Main 로그만 봄 | 중앙 로그 저장소 |
| 오류 코드표 (`errors.py`) | 같은 파일 | 한쪽만 새 코드를 쓰면 상대는 기본 문구 | 계약 패키지에 포함 (MINOR로) |
- 하위 agent 주소는 `*_AGENT_URL` 환경 변수로. 데모의 "127.0.0.1에만 바인딩"은 사내망 주소 + 인증(서비스 간 토큰)으로 바꾼다.

---

## 10. 새 하위 agent를 붙이는 순서

1. `agents/<name>_agent/handler.py`에 `handle(req: AgentRequest) -> AgentResponse` 작성. LLM 없이 고정 응답부터.
2. `make_app("<name>", handle)`로 서버를 띄우고 `/health` 확인. `contracts/schemas.py`의 `AgentName`, 설정의 포트·타임아웃(`contracts/config.py`)에 추가.
3. Main에 도구 하나 추가(`agents/main_agent/tools.py`): 안에서 `call_agent("<name>", task, refs)` → `format_for_llm(resp)`. 도구 설명 문서(`TOOL_DOC.md`)에 "언제 부르나 / 지시문 쓰는 법 / 돌려주는 것"을 적는다 — Main의 LLM은 이 설명만 보고 부른다.
4. 정보 부족·권한 없음·시스템 오류를 각각 돌려주는 테스트를 쓴다(LLM 없이).
5. 평가 문항을 추가한다(라우팅: 이 질문은 이 agent로 가야 한다).
6. 그다음에 agent 안쪽을 만든다.

안쪽보다 **계약과 테스트가 먼저**다. 그래야 다른 agent와 Main을 고치지 않고 안쪽을 바꿀 수 있다.
