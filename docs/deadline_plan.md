# M-7. 하위 agent에 마감 시각 전달 — 개발 계획

> B40의 남은 한계: Main(또는 분석 agent)이 기다리기를 그만둬도 **하위 agent는 끝까지 일한다.**
> 결과는 버려지는데 LLM 비용·DB·빌드 시간을 계속 쓴다. 다음 요청도 그만큼 느려진다(agent는 worker 1개).

## 1. 지금 생기는 일
- Main이 분석 agent를 타임아웃 195초로 부름(B40) → 195초에 Main은 포기하고 답을 씀
- 분석 agent는 그걸 모른 채 300초까지 일하고, 그 안에서 DB agent도 부름 → 전부 버려짐
- 그동안 분석 agent에 온 다음 요청은 줄을 서서 기다림

## 2. 방식 — 요청에 "남은 시간"을 실어 보낸다
- 계약 1.7.0: `AgentRequest.time_budget_s: float | None` (선택 필드, 기존 호환)
  - **절대 시각이 아니라 남은 초**로 보낸다 — 서버가 여러 대가 되어도 시계 차이 영향이 없다. 받은 쪽이 자기 시계로 마감을 계산.
- 보내는 쪽 (`contracts/client.call_agent`):
  - 실제 타임아웃 = `min(지정 타임아웃, 내 마감까지 남은 시간)`
  - `time_budget_s` = 실제 타임아웃 − **여유 3초** → 하위 agent가 호출자보다 먼저 멈추고 "시간 초과" 응답을 돌려줄 수 있게(HTTP 끊김 대신 정상 응답)
  - 내 마감이 이미 지났으면 하위 agent를 부르지 않고 바로 "시간 초과"
- 받는 쪽 (`contracts/server.py`): `time_budget_s`가 있으면 요청 문맥에 마감 시각을 넣는다(`contracts/context.py`). 하위 호출에도 자동 전파 — 분석 → DB도 분석의 남은 시간 안에서.

## 3. 멈추는 곳 — U7 취소의 확인 지점을 그대로 쓴다
`contracts/cancel.py`의 확인이 "취소됐나" 옆에 "마감이 지났나"도 본다.
- LLM 호출 직전·도구 실행 직전(tool_hooks), 하위 호출 직전(client), SQL 실행 중(executor), 빌드·계산 프로세스 실행 중(run_process)
- 마감이 지나면 `DeadlineExceeded` 예외 → 서버 입구가 `error_kind="system"` + `"[시간 초과] … 범위를 좁혀 다시 요청하세요"`로 응답
  (새 오류 종류는 만들지 않는다 — Main 프롬프트의 `[시스템 오류]` 처리 규칙 그대로 적용)
- 진행 화면: 그 agent 줄이 "시간 초과"로 끝난다.
- handler가 예외를 삼켜 **실패**로 끝났으면 서버 입구에서 시간 초과로 바꿔 응답한다.
  마감 직후 **성공**으로 끝난 결과는 버리지 않는다 — 호출자는 여유(3초) 동안 아직 기다리고 있다.

## 4. 바꾸는 파일
- `contracts/schemas.py` (1.7.0, 필드 추가), `contracts/context.py` (마감 문맥), `contracts/client.py`, `contracts/server.py`, `contracts/cancel.py`
- 확인 지점 코드는 이미 `cancel`을 부르고 있어 **agent 코드는 바꾸지 않는다** (DB executor·builder·sandbox·tool_hooks)
- `AGENT_DESIGN.md` 계약 표, `docs/bug_log.md` B40 남은 것 갱신, `apply_guide/03` 주의점

## 5. 테스트
- `call_agent`가 `time_budget_s = min(타임아웃, 남은 시간) − 3`을 싣는지 / 마감 지났으면 부르지 않는지
- 서버: 예산 1초짜리 요청 → handler 안 도구 확인에서 멈추고 `[시간 초과]` 응답
- 문맥 전파: 마감 10초 문맥에서 DB 호출(기본 60초) → 실제 타임아웃 ≈10초
- SQL 실행 중 마감 → 중단 / 프로세스 실행 중 마감 → 종료
- 필드 없는 요청(평가 스크립트·옛 호출자)은 지금과 똑같이 동작
- 취소와 마감이 섞여도 각각 맞는 응답(취소 우선)

## 7. 결과 (2026-11-26)
- 구현: `schemas.py`(1.7.0 `time_budget_s`), `context.py`(마감 문맥·`remaining_time`), `client.py`(타임아웃 = min(지정, 내 남은 시간), 하위에 −3초), `server.py`(마감 문맥 설정·`[시간 초과]` 응답·진행 "시간 초과"·invoke 로그에 `time_budget_s`·`timed_out`), `cancel.py`(`DeadlineExceeded`, 확인 지점·`checker`가 마감도 봄). agent 코드는 DB executor 한 줄만.
- 테스트 `tests/test_deadline.py` 10개, 전체 460 통과
- 브라우저 확인은 하지 않음 — 실제로 마감에 걸리게 하려면 수 분짜리 요청이 필요(비용). 동작은 서버 테스트(0.5초 예산 → 멈춤)로 확인

## 6. 한계
- 진행 중인 LLM 호출 하나는 끝나야 멈춘다(취소와 같음). 그래서 여유를 3초로 두되, LLM이 긴 답을 쓰는 중이면 호출자의 HTTP 타임아웃이 먼저 올 수 있다 — 그때도 하위 agent는 다음 확인 지점에서 멈춘다.
- 크기: 반나절
