# 도구 실행 Hook 계획 (H0~H3)

## 목표
Fab agent(Main·DB·분석)가 도구를 실행할 때마다
1. **실행 전 권한 확인**: 설정 파일에 허용된 도구·조건만 실행. 거부하면 도구 대신 "권한 없음" 결과를 LLM에 돌려준다 (agent가 죽지 않음).
2. **실행 내역 로깅**: 누가(agent)·무엇을(도구, 인자 요약)·결과(허용/거부, 성공/오류, 걸린 시간)를 `shared/logs/tool_audit.jsonl`에 한 줄씩.

코드 생성 agent는 LLM이 도구를 고르지 않는 고정 워크플로라, 같은 hook을 단계(DB 호출·빌드·테스트·재생) 실행에 걸어 로깅·권한 확인만 한다.

## 구조
```
config/tool_settings.json      # Claude Code settings.json 비슷한 형식
contracts/tool_hooks.py        # 권한 판정 + 감사 로그 + LangChain 미들웨어
```
`tool_settings.json` 예:
```json
{
  "logging": {"path": "shared/logs/tool_audit.jsonl", "max_arg_chars": 300},
  "permissions": {
    "default": "deny",
    "db":       {"allow": ["run_sql", "list_tables", "describe_table", "..."]},
    "analysis": {"allow": ["*"], "deny": ["run_python:*import os*"]},
    "main":     {"allow": ["ask_db", "ask_analysis", "ask_codegen", "..."]},
    "codegen":  {"allow": ["db_call", "build", "test", "replay"]}
  },
  "hooks": {"pre_tool": [], "post_tool": []}
}
```
- 규칙 형식: `도구이름` 또는 `도구이름:인자패턴`(glob). deny가 allow보다 우선. 목록에 없으면 default.
- 붙이는 방법: `create_agent(..., middleware=[ToolHookMiddleware("db")])` — LangChain의 `wrap_tool_call`로 모든 도구 호출을 감싼다. 도구 코드는 안 바뀐다.
- 설정 파일은 실행 중에도 수정 시각을 보고 다시 읽는다.

## 단계
- **H0** 설정 파일 + 판정 함수 + 단위 테스트 (허용/거부/deny 우선/인자 패턴/default)
- **H1** 감사 로그 + LangChain 미들웨어, DB·분석·Main에 연결 (API 키·긴 인자는 잘라서/가려서 기록)
- **H2** 코드 생성 단계에 연결
- **H3** 검증: 기존 테스트 전체 + 평가 몇 문항 재실행 → 로그 확인, 일부러 막은 도구가 거부되는지 확인

## H1 결과 (완료)
- 계약 1.3.0: `AgentRequest.user = {user_id, dept}`. 웹 → Main → 하위 agent로 contextvars를 따라 자동 전달.
- 부서는 서버가 `config/users.json`에서 찾는다 (화면이 보낸 부서는 믿지 않음). 없는 사용자는 거절.
- `tool_settings.json`의 `departments`: 규칙 `agent:도구[:인자패턴]`. 부서 규칙 **그리고** agent 규칙을 둘 다 통과해야 실행.
  - 공정설계: 전부 / 회로설계: 조회·분석만(코드 생성 금지) / 인사: 없음 / `_anonymous`(사용자 정보 없는 평가·개발 스크립트): 전부
- 감사 로그 `shared/logs/tool_audit.jsonl`: agent·도구·trace_id·user_id·부서·인자(비밀 가림, 300자)·허용/거부·규칙·결과·시간.
- 실제 확인: 회로설계 코드 생성 → 거부, 인사 조회 → 거부, 공정설계 조회 → 실행, 미등록 사용자 → 거절.
- 남은 것: 웹 '개발용 라우터'(Main 없이 직접 호출)는 Main 도구 단계를 거치지 않는다 → 하위 agent의 부서 규칙만 적용. 코드 생성 agent는 H2에서 연결.

## H2 결과 (완료)
- 코드 생성 agent: DB 호출(`db_call`), configure·build(`build`), `test`, `replay` 단계마다 권한 확인 + 감사 로그.
- 거부되면 not_allowed로 바로 끝낸다 (권한 문제는 코드를 고쳐도 안 풀리므로 LLM 수정 루프에 보내지 않음).
- 실제 확인: 회로설계가 codegen을 직접 호출해도 첫 DB 호출에서 거부 / 공정설계는 DB 3회·빌드 2·테스트·재생 모두 기록.
- 남은 것: 거부되기 전에 요구 해석 LLM 1회는 이미 쓰인다 (부서 규칙이 `codegen:*` 전체 금지면 요청 입구에서 막는 개선 가능).

## 거부 응답 정리 (완료)
- 요청 입구(contracts/server.py): 부서가 그 agent의 도구를 하나도 못 쓰면 LLM을 부르지 않고 바로 not_allowed.
- 실행 중 거부 때문에 실패하면 LLM 문장 대신 정해진 not_allowed 문구 (도구 이름 노출·missing_info 오분류 방지).
- 실제 확인: 인사→DB·분석, 회로설계→코드 생성 직접 호출이 셋 다 not_allowed, 합계 0.8초 (LLM 호출 0).

## H3 결과 (완료, 2026-11-25) — 표본 평가 재실행 (사용자 정보 없는 요청 = `_anonymous` 규칙)
| agent | 문항 | 결과 |
|---|---|---|
| DB | E01, M02, H03, R02, R03 | 5/5 |
| 분석 | T1, S2, M2 | 3/3 |
| 코드 생성 | G-D1, G-M1, G-R1 | 3/3 (G-D1 빌드 첫 시도 통과) |
| Main | A01, B01, C01, X02, S1 | 4/5 시나리오 (B01만 실패) |
- 감사 로그: 평가 중 도구 호출 100건 전부 기록 (db 23 · 분석 58 · 코드 생성 14 · main 5), 거부 0건 → hook이 기존 동작을 막지 않음.
- B01 실패는 hook과 무관: 분석이 CH-B 수율을 78.09%로 계산(기대 78.12%) — bug_log B32.

## 확인할 것
- 현재 각 agent의 실제 도구 이름으로 allow 목록을 채운다 (기본 동작은 지금과 동일해야 함).
- 거부 결과 문구는 LLM이 다른 방법을 찾도록 "이 도구는 권한이 없다: 이유"로.
