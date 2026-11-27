# 하위 호출 실패를 정확히 전달하기 plan — B47 · B48 (2026-11-27)

관련: `docs/failure_handling_plan.md`(원인 코드 T4), `docs/flow_error_plan.md`(발견 경위), `apply_guide/04_agent_communication.md`(통신 계약)

## 0. 목적
하위 agent 호출이 실패했을 때 ① 실패의 **종류**가 바뀌지 않고(B47) ② 실패의 **표현**이 걸러져서(B48) 위로 전달되게 한다.
데이터와 무관한 통신·오류 처리 문제다. 정상 동작에서는 안 보이고 장애 때만 드러난다.

## 1. 실제로 본 것 (2026-11-27, DB agent를 내리고 질문)
| | 질문 | 결과 |
|---|---|---|
| B47 | "지난주 수율 하락 원인 찾아서 … 인터록 C++로 만들어줘" | 분석 agent가 DB를 **5번** 불렀고 모두 `AGENT_DOWN`. 그런데 응답은 `missing_info`(정보 부족). Main 단계 상태도 정보 부족 |
| B48 | 같은 질문 | Main 답: "DB agent 서버(`[WinError 10061]` — 연결 거부)가 정상 상태인지 담당 팀에 확인해 주세요" |
| B48 | "LT1120-02 Lot 수율 알려줘" | Main 답: "서버 프로세스가 실행 중인지 확인이 필요합니다" |

## 2. 원인 (코드에서 확인)
### B47
1. 분석 agent의 DB 도구(`agents/analysis_agent/tools.py: call_db_agent_impl`)는 실패를 문자열로 LLM에 돌려준다. 시스템 오류에 대한 안내가 없어 LLM이 같은 호출을 상한(5회)까지 되풀이한다
2. LLM이 결국 최종 답을 "[정보 부족] …"으로 시작하면 `handler.build_response`가 **무조건** `missing_info`로 바꾼다 — 그 요청 안에서 하위 호출이 시스템 오류였는지 보지 않는다
3. 서버 틀(`contracts/server.py: _attach_cause`)은 `missing_info` 응답에는 원인(`caused_by`)을 붙이지 않는다 → 위에서는 흔적이 없다
- 하위 실패 기록(`contracts/context.py: sub_failures()`)은 이미 요청마다 쌓인다 — 판단에 쓸 재료는 있다

### B48
1. `contracts/client.py: call_agent`가 실패 응답의 `error`에 개발자용 문장을 넣는다: `"db agent에 연결하지 못했습니다 ([WinError 10061] …). 프로세스가 떠 있는지 확인하세요."`
2. `format_for_llm`이 그 `error`를 **그대로** 도구 결과로 LLM에 준다 → LLM이 답에 옮긴다
3. 사용자용 문장(원인 코드표 `contracts/errors.py: describe` — "DB agent 서버에 연결하지 못했습니다 / 잠시 후 다시 시도…")은 화면의 "확인할 점"에만 쓰이고 LLM에는 가지 않는다
- 같은 길로 새는 것: 하위 agent 내부 예외(`"analysis agent 내부 오류: TypeError: …"`), HTTP 오류 문장, 계약 형식 오류 문장

## 3. 바꾸는 것
### 3-1. B48 — LLM에 주는 실패 문장을 사용자용으로 (`contracts/client.py`)
- `format_for_llm(resp, agent)`: **시스템 오류**면 `resp.error` 대신 코드표의 문장으로
  ```
  [시스템 오류] DB agent 서버에 연결하지 못했습니다. (다시 시도: 가능)
  사용자에게는 이 문장과 '잠시 후 다시 시도하고, 계속되면 관리자에게 문의하세요'만 전한다. 오류 원문·서버·프로세스 이름을 덧붙이지 않는다.
  같은 요청을 지금 다시 보내지 않는다.
  ```
  - 원인이 아래에서 올라왔으면(`caused_by`) 그 원인의 문장을 쓴다(분석이 DB 때문에 실패 → "DB agent 서버에 연결하지 못했습니다")
- 정보 부족·권한 없음·취소는 지금 그대로 (그 문장은 사용자에게 전할 내용이다)
- 오류 원문은 **로그에만**: `call` 로그에 `error`(300자) 추가 → 추적 보기·흐름도 상세(관리자)에서 본다
- 호출하는 곳 3곳(`main_agent/tools.py`, `analysis_agent/tools.py`, `codegen_agent/facts.py`)에 agent 이름 인자 전달
- Main 프롬프트 한 줄: "`[시스템 오류]`는 받은 문장으로만 안내한다. 내부 오류 내용·서버 이름·원인 추측을 쓰지 않는다"
- (선택) Main 답 대조(`answer_check`)에 **내부 문자열 검사**: 답에 `WinError`·`Traceback`·`HTTP 5xx`·`127.0.0.1`·`:37xx`·`agents.` 같은 패턴이 있으면 숫자 문제와 같은 방식으로 한 번 다시 쓰기. 위 변경으로 LLM이 원문을 못 보게 되면 거의 발동하지 않겠지만, 다른 길(대화 기억에 남은 옛 문장 등)의 안전망

### 3-2. B47 — 시스템 오류를 되묻기로 바꾸지 않는다 (`agents/analysis_agent/`)
1. **도구에서 멈춤** (`tools.py: call_db_agent_impl`): DB 호출이 "닿지 못함" 계열(`AGENT_DOWN`·`AGENT_HTTP`·`BAD_CONTRACT`·`CONTRACT_MISMATCH`)로 실패하면 상태에 표시(`s.db_unreachable = 코드`)하고, 이후 DB 호출은 **부르지 않고** 바로
   `[중단] DB에 연결할 수 없어 더 조회하지 않는다. 이미 받은 데이터가 있으면 그것으로 결론을 내고(한계에 '일부 데이터를 조회하지 못함'), 없으면 '[시스템 오류]'로 시작해 끝내라.`
   - 시간 초과(`AGENT_TIMEOUT`)·DB 쿼리 오류는 조건을 바꾸면 될 수 있으므로 지금처럼 다시 시도 허용(상한 안에서)
2. **응답 종류를 코드가 정한다** (`handler.py: build_response`): LLM이 뭐라고 쓰든
   - 이 요청에서 하위 호출이 시스템 오류로 끝난 적이 있고 **성공한 조회가 하나도 없으면** → `AgentResponse.fail(kind="system", code=가장 아래 원인)` — `_attach_cause`가 `caused_by`를 붙여 위로 올린다
   - 성공한 조회가 있으면 답은 그대로 내되 판단 근거에 `검증: 일부 데이터를 조회하지 못했습니다 (원인)` 한 줄 → Main의 "확인할 점"에 나온다
   - 하위 실패가 없을 때의 "[정보 부족]"은 지금 그대로
3. 코드 생성 agent(`facts.py`)도 DB를 부른다 — 같은 문제가 있는지 **확인만** 하고, 있으면 같은 규칙을 적용(범위가 커지면 따로 보고)

### 3-3. 공통 규칙으로 문서에 (`apply_guide/04`)
- "하위 호출이 시스템 오류면, 부른 agent는 그것을 정보 부족으로 바꾸지 않는다 — 응답 종류는 LLM의 문장이 아니라 코드가 실패 기록으로 정한다"
- "LLM에 주는 실패 문장은 사용자용 문구(코드표)로. 오류 원문은 로그에만"
- "연결 실패는 같은 요청 안에서 다시 부르지 않는다(재시도는 호출 계층에서 1회 이미 했다)"

## 4. 바꾸는 파일
- `contracts/client.py`(format_for_llm, call 로그), `agents/main_agent/tools.py`·`prompts.py`, `agents/analysis_agent/tools.py`·`handler.py`·`state.py`, `agents/codegen_agent/facts.py`(인자 전달 + 확인)
- (선택) `agents/main_agent/answer_check.py`
- `tests/test_failure_codes.py` 또는 새 `tests/test_sub_failure.py`, `tests/analysis_agent/` 보강
- `docs/bug_log.md`(B47·B48 수정으로), `apply_guide/04`·`03`

## 5. 테스트 (LLM 없음)
- `format_for_llm`: AGENT_DOWN 응답 → 코드표 문장, `WinError`·"프로세스" 없음 / caused_by가 있으면 아래 원인의 문장 / 정보 부족·권한 없음은 원래 문장 그대로
- `call` 로그에 오류 원문이 남는다
- 분석 도구: DB가 AGENT_DOWN → 두 번째 호출은 `call_agent`를 부르지 않고 `[중단]` (호출 수 1) / AGENT_TIMEOUT은 다시 부를 수 있다
- 분석 응답: 하위 시스템 오류 + 성공한 조회 없음 + LLM 답 "[정보 부족] …" → `status=error, error_kind=system, error_code=AGENT_DOWN` / 성공한 조회가 있으면 ok + 검증 메모 / 하위 실패 없는 "[정보 부족]"은 `missing_info` 그대로
- Main: 도구 결과에 원문이 없으므로 가짜 LLM이 받은 문자열에 `WinError`가 없다
- 기존 테스트 전체 통과(실패 문장을 검사하던 테스트가 있으면 새 문장에 맞게 — 판정 기준은 유지)

## 6. 확인 (실제 LLM — 비용 작음, 돌리기 전에 묻는다)
- DB agent를 내리고 같은 두 질문: ① 분석 요청 → 단계 상태가 `system`, DB 호출 1회(전에는 5회), 답에 내부 문자열 없음, 흐름도 배너가 분석 → DB 실패 1건 ② 단순 조회 → 답에 "프로세스"·오류 원문 없음
- 이번에야말로 **막힌 호출 사유**(흐름도, `step_errors`)도 함께 확인된다: 분석이 시스템 오류로 끝나면 Main이 코드 생성을 `BLOCKED`로 막는다
- DB를 다시 올리고 Main 회귀 평가 13턴 1회(프롬프트를 바꾸므로)

## 7. 위험
- 실패 문장이 짧아져 LLM이 상황을 덜 이해할 수 있다(예: 무엇을 다시 시도하라고 할지) → 코드표의 "할 일"·"다시 시도 가능"을 함께 준다
- "성공한 조회가 하나도 없으면 시스템 오류"가 너무 넓을 수 있다: DB 없이도 답할 수 있는 분석(문서만으로) → 조건을 "하위 시스템 오류가 있었고, 그 뒤 성공한 조회가 없고, LLM이 정보 부족 또는 빈 답으로 끝냈을 때"로 좁힌다. 정상 답을 낸 경우는 건드리지 않는다
- 다른 작업이 `contracts/client.py`를 최근에 고쳤다(계약 버전 대조) — 시작 전에 최신 상태를 다시 읽는다

## 9. 구현 결과 (2026-11-27)
- 계획대로 구현(선택 항목인 내부 문자열 검사 포함). 테스트 621개 통과(새 `tests/test_sub_failure.py` 12개)
- 실제 확인 (DB agent를 내리고):
  | | 전 | 후 |
  |---|---|---|
  | 분석의 DB 호출 | 5회 | 1회 |
  | 분석 응답 | `missing_info` | `system`, caused_by = db · AGENT_DOWN |
  | Main 답 (분석 요청) | "DB agent 서버(`[WinError 10061]` — 연결 거부)…" | "현재 시스템 오류로 분석을 시작하지 못했습니다. 잠시 후 다시 시도해 주시고…" |
  | Main 답 (단순 조회) | "서버 프로세스가 실행 중인지 확인이 필요합니다" | "현재 시스템에 연결하지 못해 … 조회하지 못했습니다. 잠시 후 다시 시도해 주시고, 문제가 계속되면 관리자에게 문의해 주세요" |
  | 흐름도 | 분석 칸이 되묻기(노랑) | "분석 agent → DB agent 호출 실패 — 연결하지 못했습니다" 1건, Main 요약 로그에 `step_errors` |
- Main 회귀 평가 13/13턴 (`eval/results/main_sub_failure_20261127_172435.json`)
- 내부 문자열 검사는 이번 확인에서 발동하지 않음(LLM이 원문을 못 받으므로) — 가짜 답으로만 확인
- 막힌 호출 사유(흐름도)는 이번에도 실제로 못 봄: 분석이 시스템 오류로 끝나자 Main이 코드 생성을 아예 부르지 않았다(막을 호출이 없었다)

## 8. 크기
코드·테스트 2~3시간, 확인 20분
