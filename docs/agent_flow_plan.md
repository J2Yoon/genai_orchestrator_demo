# agent 흐름도 plan — 질문 하나가 agent 사이를 어떻게 오갔는지 그림으로

참고: car-doctor 프로젝트의 계층도·재생 방식 (`car-doctor/frontend/js/ui/agentTree.js`, `player.js`, `backend/run_store.py`).

## 0. 목표
- 답을 기다리는 동안: 계층도(사용자 → Main → DB · 분석 · 코드 생성 → 각자의 도구)에서 **지금 일하는 칸에 불**이 켜진다.
- 끝난 질문: 저장된 기록으로 **LLM을 다시 부르지 않고 재생**한다(시연용, 비용 0).
- 범위 밖: 새 로그 체계, agent 코드의 큰 변경, 실시간 SSE 전환.

## 1. 지금 있는 것 (재사용)
| 있는 것 | 위치 | 흐름도에 쓰는 법 |
|---|---|---|
| 진행 이벤트 `{ts, agent, depth, kind(start/end/info), step, label, status, elapsed_ms}` | `contracts/progress.py` → `shared/progress/<trace_id>.jsonl` | 그대로 흐름도 이벤트의 원료. 4개 agent가 이미 같은 파일에 쓴다 |
| 진행 조회 `/api/progress/{trace_id}?after=&wait=` (롱 폴링) | `web/app.py`, `web/index.html` | 실시간 흐름도도 같은 조회를 쓴다 → 서버 추가 없음 |
| 추적 보기(관리자) | `contracts/trace_view.py`, `web/trace.html` | 끝난 질문의 시간·토큰은 여기서. 흐름도에서 링크만 |

car-doctor는 한 프로세스라 `emit`을 바로 넘겼지만, 우리는 프로세스가 나뉘어 있어 **이미 공유 파일에 쌓이는 진행 이벤트를 원료로 쓰는 것**이 가장 싸다.

## 2. 이벤트 → 흐름도 변환 (화면 쪽, 서버 변경 최소)
진행 이벤트 한 줄을 car-doctor 형식 `{from, to, kind}` 로 바꾸는 함수 하나(`web/flow.js`의 `toFlow(ev)`):

| 진행 이벤트 | 흐름도 |
|---|---|
| main start `call_db_agent` 등 | Main → DB agent 칸 `call`, DB 칸 켜기 |
| 하위 agent의 end(같은 step) | DB → Main `result`, 실패면 빨간 테두리 |
| agent start `<도구>` (run_sql, run_python, search_docs, save_analysis …) | agent → 도구 칸 `call` |
| 그 도구 end | 도구 → agent `result` |
| `thinking`(모델 호출 중) | 해당 agent 칸 '생각 중' 표시(유지) |
| 최종 답 | Main → 사용자 `final` |

- 확인 필요: 진행 이벤트에 **도구 start/end가 모두 짝지어 남는지**, 동시 호출(B46 병렬)일 때 짝을 step+순서로 맞출 수 있는지. 안 되면 progress.emit에 `call_id` 한 칸 추가(유일한 서버 변경).
- 내부 내용(SQL 전문 등)은 지금처럼 넣지 않는다 — 흐름도는 누가·무엇을·성공 여부만.

## 3. 계층도 정의 (`web/flow.js`)
```
사용자
└ Main  [도구: 세션 기억 · 답 검사]
  ├ DB agent        [list_tables · describe_table · probe_values · run_template · run_sql]
  ├ 분석 agent      [call_db_agent · run_python · search_docs · read_skill · save_analysis]
  │   └ (분석이 부르는 DB agent는 같은 DB 칸을 다시 켬, 선에 '분석 경유' 표시)
  └ 코드 생성 agent [템플릿 · 코드 검사]
```
- 도구 이름 목록은 `progress.TOOL_LABEL`의 키에서 가져와 화면과 서버가 어긋나지 않게 한다(`/api/flow/tools` 하나 또는 정적 json 생성).
- 칸 위에 마우스: 도구 설명·정의 위치(car-doctor의 TOOL_INFO 방식). 설명은 각 agent `TOOL_DOC.md` 첫 줄에서.

## 4. 화면
- 질문 화면 오른쪽(또는 진행 상태 영역 위)에 접을 수 있는 **흐름도 패널**. 아래에 한 줄 기록(누가 → 누구 · 무엇 · 몇 초).
- 줄을 누르면 label·detail·elapsed만 보여 줌(관리자면 추적 보기 링크).
- 재생 조작: 처음부터 / 이전 / 다음 / 끝까지 / 배속 — car-doctor `player.js` 구조 그대로(실시간과 재생이 같은 길).

## 5. 재생 (끝난 질문)
- 지금 progress 파일은 **24시간 후 지움**(`KEEP_SECONDS`). 재생하려면 끝날 때 복사본을 남겨야 한다:
  `shared/flow/<trace_id>.jsonl` (진행 이벤트 그대로, 보관 기간 설정 `FLOW_KEEP_DAYS` 기본 14일).
- 조회: `GET /api/flow/{trace_id}` — 본인 질문 또는 관리자만(추적 보기와 같은 권한 규칙).
- 시연용 '대표 질문 재생' 목록: `eval` 결과 중 고른 trace_id 몇 개를 화면에서 바로 재생.
- 회사 적용 시 저장 위치는 `docs/data_storage_design.md`의 S3 산출물 규칙을 따른다(apply_guide에 반영).

## 6. 단계 (각 단계 끝에 pytest 전체)
| 단계 | 내용 | 확인 |
|---|---|---|
| F1 | 진행 이벤트 짝짓기 조사, 필요하면 `call_id` 추가 | 실제 질문 1건의 jsonl로 start/end 짝 100% |
| F2 | `toFlow` 변환 + 단위 테스트(저장된 jsonl 표본 → 흐름 이벤트 목록) | pytest(파이썬 쪽 변환을 함께 두면) 또는 표본 비교 |
| F3 | 계층도·불 켜기·한 줄 기록, 실시간 연결 | 브라우저에서 mock 서버로 1건 |
| F4 | 끝날 때 복사본 저장 + `/api/flow/{id}` + 재생기 | 서버 재시작 후 재생 |
| F5 | 권한(본인/관리자), 문서 · apply_guide 03(항목 행)·01(데모 전용 여부) 반영 | 남의 trace 403 |

- mock 서버로 개발하고, 실제 agent 질문 1건(LLM 비용)은 F3·F4 끝에 **승인 후** 한 번.

## 7. 정한 것 (2026-11-27)
1. 위치: **추적 보기 `/trace`** 안. 요청을 고르면 기존 시간 표 위에 흐름도 + 재생 조작. 질문 화면에는 넣지 않는다.
2. 보는 사람: 추적 보기와 같음(관리자만, `trace_view.can_view`).
3. 재생 보관: 14일 기본(`FLOW_KEEP_DAYS`).

## 8. 구현 결과 (2026-11-27)
- F1: 진행 이벤트만으로 충분 — agent 시작(`step=agent`)과 depth로 부모를 정하고, 같은 칸의 start/end를 개수로 짝지음. `call_id` 추가 불필요(서버 이벤트 형식 변경 없음).
- 보관: `progress._prune`가 24시간 지난 jsonl을 `shared/flow/`로 옮기고, `FLOW_KEEP_DAYS`(기본 14, 0이면 바로 삭제) 지나면 지움. `progress.read_flow()`는 progress/ → flow/ 순으로 읽음.
- API: `GET /api/trace/{trace_id}/flow?user_id=` — 추적 보기와 같은 관리자 권한·조회 감사.
- 화면: `/trace`에서 요청을 고르면 시간 흐름 위에 **agent 흐름도**(계층도 + 도구 칩 + 한 줄 기록), 처음부터·이전·재생/멈춤·다음·끝까지·배속. 고르면 바로 재생. 줄을 누르면 그 단계로 이동.
  분석이 부른 DB는 분석 칸 아래 DB 칸으로 따로 보임. 같은 도구 여러 번은 ×N.
- 테스트: `tests/test_progress.py` 보관·만료 2개, `tests/test_trace_view.py` 흐름 API 권한. 전체 591 통과. 브라우저(임시 :8010)에서 분석 요청 1건 재생 확인, 콘솔 오류 없음.
- 남은 것: 질문 화면의 실시간 흐름도(이번 범위 아님), 동시 호출이 같은 칸에 겹칠 때 어느 호출이 끝났는지 구분 못 함(개수만 셈).
