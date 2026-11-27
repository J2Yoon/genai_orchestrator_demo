# 흐름도 상세 plan — 줄을 누르면 "무슨 도구를, 무슨 입력으로, 어떻게 끝났나"

앞 단계: `docs/agent_flow_plan.md` (추적 보기 `/trace`의 agent 흐름도, eca7620).

## 0. 목표와 범위
- 흐름도의 한 줄(도구 시작·끝, 하위 agent 호출)을 누르면 아래 상세 칸에 그 호출의 **입력과 결과 상태**를 보여 준다.
- **1단계(이번): 이미 쌓이는 로그만 쓴다. 새 기록 없음, agent 코드 변경 없음.**
- 2단계(나중, 따로 승인): 도구 **결과 앞부분**(표 20행·글 2,000자) 기록 — 실제 데이터가 로그에 남으므로 크기·민감도·보관을 정한 뒤.

## 1. 쓸 로그 (tr-18af823daa로 확인)
| 로그 | 위치 | 한 줄에 있는 것 | 상세 칸에 보일 것 |
|---|---|---|---|
| 도구 감사 | `shared/logs/tool_audit/<날짜>.jsonl` (`tool_hooks.audit`) | agent, tool, args(비밀 가림·길이 자름), decision(allow/deny), rule, reason, outcome, elapsed_ms | 입력 인자 전부, 허용/거부와 사유, 성공/실패, 시간 |
| DB 도구 | `shared/logs/db/…` `event=tool` | tool, sql, params | `run_sql`: SQL 전문 + 파라미터 |
| DB 해석 | `event=structured` | structured, verdict | DB agent 칸: 질문 해석 결과 |
| 분석 계산 | `shared/logs/analysis/…` `event=python` | n, ok, code, error | `run_python`: 코드 + 오류 |
| 분석 계획·요약 | `event=plan`, `summary` | plan, planned_skill, skill, db_calls… | 분석 agent 칸: 계획한 절차 |
| Main 요약 | `shared/logs/main…` `event=summary` | tasks, route, step_status | Main 칸: 맡긴 일 목록 |

- 읽기는 `trace_view`처럼 `contracts.log_utils.read_events`로 trace_id만 골라 읽는다(LLM 없음).
- 로그 보관 기간이 흐름 보관(14일)보다 짧으면 상세 없이 흐름만 보인다 — 화면에 "상세 기록 없음".

## 2. 진행 이벤트와 로그 짝짓기
진행 이벤트(start/end)에는 호출 번호가 없으므로:
1. 같은 `(agent, tool)` 안에서 **시간 순서 n번째 진행 start ↔ n번째 감사 줄**로 맞춘다.
2. 동시 호출(병렬)로 순서가 뒤섞일 수 있으니 진행 end의 `elapsed_ms`와 감사 `elapsed_ms`가 가장 가까운 것으로 보정.
3. `run_sql`은 DB `event=tool`의 n번째, `run_python`은 분석 `event=python`의 `n`으로 추가 정보를 붙인다.
4. 짝을 못 찾으면 그 줄은 진행 이벤트 내용만 보여 준다(틀린 짝을 보여 주지 않는 쪽).
- 거부된 호출(decision=deny)은 진행 이벤트가 없을 수 있다 → 흐름 기록에 "실행 안 함" 줄로 끼워 넣는다(시간 순서).

## 3. 서버
- `contracts/trace_view.py`에 `flow_details(trace_id) -> dict` 추가: 위 로그를 모아 `{"calls": [{agent, tool, ts, args, decision, reason, outcome, elapsed_ms, sql?, params?, code?, error?}], "agents": {agent: {plan?, structured?, tasks?}}}`.
- `GET /api/trace/{id}/flow` 응답에 `details`로 붙인다(같은 관리자 권한·조회 감사). 새 주소 없음.
- 큰 값은 서버에서 자른다: 인자·코드 8,000자, SQL 전문은 그대로(이미 감사에서 자른 길이).

## 4. 화면 (`web/trace.html`)
- 흐름도 아래에 **상세 칸** 하나. 한 줄 기록을 누르거나 재생 중 현재 줄이 바뀌면 그 호출의 상세를 보여 준다.
  - 머리: `분석 agent → run_python #3 · 성공 · 1.9초`
  - 본문: 종류별 — SQL/코드는 `<pre>`, 인자는 키·값 표, 거부면 사유를 빨강으로.
  - agent 칸(계층도의 상자)을 누르면 그 agent의 계획·해석·맡긴 일.
- 상세에 보이는 글은 모두 `esc()`로 이스케이프(로그 내용이 HTML로 실행되지 않게).

## 5. 테스트
- `tests/test_trace_view.py`: 표본 로그(감사 + db tool + analysis python + 진행 jsonl)로
  - 같은 도구 3번 호출 → 순서대로 짝 / 동시 호출 2개 순서 뒤집힘 → elapsed로 바로잡힘 / 감사 없음 → 상세 없이
  - 거부 호출이 "실행 안 함"으로 들어감 / 비관리자 403 유지 / 긴 코드 자름
- 브라우저: 기존 분석 요청 1건에서 `run_sql`·`run_python`·`call_db_agent` 줄 눌러 확인. LLM 호출 없음.

## 6. 문서
- `apply_guide/03`의 흐름도 행에 "상세는 감사 로그의 인자를 쓴다 → 감사 로그에 인자를 (비밀 가리고) 남겨야 한다, 남의 SQL·코드가 보이므로 운영자 권한" 추가.
- 이 문서 끝에 구현 결과.

## 7. 이번에 안 하는 것
- 도구 결과(표·계산 출력) 표시 — 2단계.
- LLM이 각 단계에서 쓴 생각·글 — 로그에 없고 양이 많음.
- 질문 화면(일반 사용자)에 상세 노출.

## 8. 구현 결과 (2026-11-27)
- `contracts/trace_view.py`: `flow_details()` — 감사 로그로 호출 목록(시작 = 기록 시각 − 걸린 시간 순), DB `event=tool`의 SQL·파라미터와 분석 `event=python`의 코드·오류를 같은 도구의 n번째 허용 호출에 붙임. `attach_calls()`가 진행 이벤트에 `call` 번호를 붙임(start: 안 쓴 호출 중 가장 이른 것, end: 열린 호출 중 걸린 시간이 가장 가까운 것, 거부 end: 거부 호출). 짝 없으면 비움. 코드·인자 8,000자에서 자름.
- 거부 호출은 이미 진행 이벤트(end, status=denied)가 있어 따로 끼워 넣을 필요 없었음.
- `GET /api/trace/{id}/flow` 응답에 `calls`, `agents`(분석 계획·DB 해석·Main 맡긴 일) 추가. 새 주소 없음.
- 화면: 흐름도 아래 상세 칸 — 재생·줄 클릭 때 그 호출(도구 n/N번째, 성공/실패/실행 안 함, 시간, 규칙, SQL·코드·입력·오류), agent 상자 클릭 때 계획·해석.
- 실제 요청 tr-18af823daa: 도구 호출 12개, 진행 이벤트 24줄 전부 짝 맞음. 브라우저에서 run_sql·분석 계획 확인, 콘솔 오류 없음.
- 테스트 2개(순서 짝·동시 호출 보정·거부·짝 없음·긴 코드 자름). 
- 한계: 감사 인자는 300자에서 잘려 있음(설정 `logging.max_arg_chars`) — SQL·코드는 따로 있는 전문을 씀. 결과(표·출력)는 2단계.
