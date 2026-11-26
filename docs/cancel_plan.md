# U7. 요청 취소 — 개발 계획

> 원인 분석은 3~5분 걸린다. 잘못 물었거나 범위를 잘못 잡았으면 지금은 끝까지 기다려야 한다.
> 처리 중에 **"중단"** 버튼으로 멈추고, 그때까지 한 일을 짧게 보여준다.

## 1. 사용자가 보는 모습
1. 질문을 보내면 전송 버튼이 **"중단"** 버튼으로 바뀐다.
2. 누르면 버튼이 "멈추는 중…"으로 바뀌고 진행 칸에 "지금 하는 단계가 끝나면 멈춥니다"가 뜬다 (LLM 호출 1번은 끝나야 멈춤 — 보통 수 초~30초).
3. 멈추면 답 자리에 **"요청을 취소했습니다."** + 그때까지 끝난 단계 목록(예: "DB 조회 2건 완료, 분석 도중 취소"). 진행 표시는 회색 "취소됨"으로 끝난다.
4. 같은 대화에서 바로 다음 질문을 할 수 있다 (대화 기억이 꼬이지 않음).

## 2. 동작 방식 — 취소 표시 파일
agent들은 같은 `trace_id`를 넘겨받고 같은 `shared/` 폴더를 쓰므로, **파일 하나로 모든 agent에 취소를 알린다.**

```
화면 [중단] → POST /api/cancel/{trace_id} → shared/progress/<trace_id>.cancel 생성
                                               ↑ 각 agent가 다음 단계 시작 전에 확인
```

- 새 모듈 `contracts/cancel.py`
  - `request(trace_id, user_id)` — 표시 파일 생성 (누가·언제 기록)
  - `is_cancelled(trace_id)` / `raise_if_cancelled()` — 현재 요청 문맥의 trace로 확인, 있으면 `RequestCancelled` 예외
- R4 이후(S3·공유 저장소)엔 이 모듈 안만 바꾼다 (상태 저장소 키로).

## 3. 확인 지점 (멈추는 곳)
| 위치 | 언제 | 비고 |
|---|---|---|
| `tool_hooks.wrap_model_call` | 매 LLM 호출 직전 | 가장 자주 지나는 곳 |
| `tool_hooks.wrap_tool_call` · `guarded_run` | 매 도구 실행 직전 | 권한 확인 바로 앞 |
| `contracts/client.call_agent` | 하위 agent 호출 직전 | 취소된 요청이 새 agent를 깨우지 않게 |
| DB `executor.py` | SQL 실행 중 | 이미 있는 `set_progress_handler`(30초 제한)에 취소 확인 추가 → 긴 쿼리도 즉시 중단 |
| codegen `builder.py` · 분석 `sandbox.py` | 빌드·테스트·파이썬 실행 중 | `subprocess.run` → `Popen` + 1초마다 확인, 취소면 프로세스 종료 |

## 4. 응답 방식 — 계약 1.6.0
- `ErrorKind`에 `"cancelled"` 추가 (`contracts/schemas.py`, 버전 1.5.0 → 1.6.0, 기존 필드 변경 없음)
- `contracts/server.py` `invoke`: `RequestCancelled`를 잡아 `AgentResponse.fail("취소됨", kind="cancelled")`
- Main: 하위 응답이 `cancelled`면 더 진행하지 않고 "요청을 취소했습니다" + 끝난 단계 요약으로 답한다.
  대화 기억에는 질문과 "(취소됨)"을 남긴다 — 끊긴 `tool_use`는 기존 memory_repair(B38)가 정리.
- 진행 이벤트에 `cancelled` 종류 추가 → 화면이 스피너를 멈추고 "취소됨" 표시.
- 감사 로그(`tool_audit`)에 취소 요청자·시각 기록.

## 5. 권한
- 취소는 **요청한 본인만** 가능. 진행 기록 첫 이벤트의 `user_id`와 `/api/cancel` 요청의 `user_id`가 같아야 한다. 다르면 403.
- `trace_id`는 기존 `progress.valid_client_trace` 형식 검사를 거친다 (경로 조작 방지).

## 6. 바꾸는 파일
`contracts/cancel.py`(새) · `schemas.py` · `server.py` · `client.py` · `tool_hooks.py` · `progress.py`
`agents/db_agent/executor.py` · `agents/codegen_agent/builder.py` · `agents/analysis_agent/sandbox.py` · `agents/main_agent/handler`(취소 응답)
`web/app.py`(`/api/cancel`) · `web/index.html`(중단 버튼·취소됨 표시)

## 7. 테스트
- 단위: 표시 파일 생성·확인, 형식 틀린 trace 거부, 다른 사용자 취소 403
- 도구 사이 취소 — 첫 도구 실행 뒤 표시 → 두 번째 도구 전에 멈춤 (LLM 없이 가짜 모델)
- 하위 agent 전파 — mock 서버로 `call_agent` 직전 취소 → `cancelled` 응답
- DB: 긴 쿼리 도중 취소 → 즉시 중단 / codegen: 빌드 프로세스 종료 확인
- 취소 후 같은 세션 다음 질문 정상 (memory_repair)
- 브라우저(실제 LLM): 원인 분석 도중 중단 → 30초 안에 "취소했습니다", 다음 질문 정상 — **LLM 비용 발생, 실행 전 확인**

## 8. 위험 · 한계
- 진행 중인 LLM 호출 1번은 끝나야 멈춘다 → 화면에 "곧 멈춥니다" 안내로 대응.
- 취소 표시 뒤에도 이미 끝난 하위 결과는 버린다 (부분 답은 만들지 않음 — 반쯤 된 분석이 결론처럼 보이는 위험).
- 표시 파일은 진행 기록과 같은 보관 주기로 지운다.

## 10. 결과 (구현)
- `contracts/cancel.py` — 표시 파일·본인 확인·`run_process`(취소 시 프로세스 트리 종료, Windows `taskkill /T`)·`checker`(0.5초 간격 확인)
- 서버 입구(`contracts/server.py`)는 handler가 예외를 삼켜도 취소된 요청이면 결과를 버리고 `cancelled`로 응답
- Main은 취소 시 "요청을 취소했습니다. 취소 전에 끝난 단계: …" — 다음 질문은 memory_repair로 정상
- 테스트 `tests/test_cancel.py` 11개 (도구·모델·하위 호출·SQL·프로세스·Main·웹 API). 전체 443 통과
- 취소 응답에는 산출물·추천·'어떻게 찾았나'를 붙이지 않는다 (답 문장과 화면을 맞춤)
- 세션 메모: 취소된 턴은 `cancelled`로 기록, 그 턴의 중간 산출물은 목록에서 빼고, 다음 턴 메모에 "직전 질문은 취소됨 — 이어서 하지 말 것"
- 남은 일: 취소된 trace의 산출물 파일 정리(로컬은 보관 주기, S3는 tmp/ + lifecycle — `docs/data_storage_design.md` 방향)
- 남은 확인: 브라우저에서 실제 분석 도중 중단 (LLM 비용)

## 9. 일정
약 1일 — 계약·cancel 모듈·확인 지점(0.5일) → Main 응답·화면(0.3일) → 테스트·브라우저 확인(0.2일)
