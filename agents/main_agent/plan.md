# Main agent 개발 계획 (분석·codegen보다 먼저 진행)

상위 계획: [`../../plan.md`](../../plan.md) / 설계: [`../../AGENT_DESIGN.md`](../../AGENT_DESIGN.md) 3.6·5.1·6장
참고 원본: `orchestrator/repos/agent-main/CLAUDE.md`, `agent-contracts/docs/orchestrator-considerations.md`(전체),
`multi-agent-design-decision.md` 5장, `clarification-flow.md`, `multi-agent-architecture-guide.md` 3·4·5장

> 개발 중 하위 agent 상태: **DB = 실제**(:3701), **분석·codegen = mock**(:3702, :3703). 분석·codegen이 완성되면 mock만 실제로 바꾸고 M7 평가를 다시 돌린다.

---

## 1. 역할 (원본 orchestrator-considerations 1장)

| 한다 | 안 한다 |
|---|---|
| 대화 맥락 보유, 라우팅(누구에게), 맥락을 푼 **자기완결 지시문** 작성, 다단계 순서 계획(분석→코드), 되묻기, 결과 종합·최종 응답 | SQL 작성, 분석 방법 결정, 코드 작성·수정, 하위 결과의 수치·결론·코드 재해석, 업무 용어 정의 풀기 |

- main의 전문성은 도메인이 아니라 **대화 맥락**. "지난주", "그 챔버", "아까 그 분석"은 main이 푼다.
- 업무 용어("수율", "B챔버")는 **사용자 표현 그대로** 넘긴다. 정의는 DB agent의 yaml이 해석한다(두 곳의 정의가 어긋나지 않게).
- 유일한 외부 노출 지점(:3700). checkpointer(대화 기억)는 main에만.

---

## 2. 전체 흐름

```
웹(:8000) ──POST /chat {message, session_id}──► Main(:3700)
                                                  │ trace_id 생성, request_context(depth=0)
                                                  ▼
                                   LangChain create_agent (checkpointer: thread_id = session_id)
                                     툴: call_db_agent / call_analysis_agent / call_codegen_agent
                                                  │  각 툴 = contracts.client.call_agent(...)
                                                  │  + 호출 기록(steps), 산출물 등록, 상한 검사  ← 코드
                                                  ▼
                                   최종 메시지(LLM) → 후처리(코드): 산출물 목록 첨부, 수치 대조 검사
                                                  ▼
            ◄── {trace_id, answer, steps[], artifacts[]}  (web/app.py ChatOut과 동일 형식)
```

패턴별 호출(AGENT_DESIGN 3장):
- A 단순 조회 → `call_db_agent`
- B 분석 → `call_analysis_agent`
- C 코드 생성 → `call_codegen_agent`
- D 분석→코드 → `call_analysis_agent` 후 응답의 `analysis_id`를 `call_codegen_agent(refs=[...])`로
- 후속 "아까 분석 기준으로 코드" → 대화 기억의 `analysis_id`로 `call_codegen_agent`만 (분석 재실행 금지)

---

## 3. 구성 요소

### 3.1 엔드포인트 (`server.py`)
| 경로 | 용도 |
|---|---|
| `POST /chat` | `{message, session_id}` → `{trace_id, answer, steps, artifacts}`. 웹이 이미 이 형식을 기대(`web/app.py`) |
| `GET /health` | 헬스체크 (웹이 이걸로 Main 연결 여부 판단 → 자동 전환) |
| `POST /internal/events` | 진행 이벤트 수신 — **6단계로 미룸**(자리만) |

- worker 1개, 핸들러는 동기 함수(FastAPI 스레드풀). main은 `/v1/invoke`를 제공하지 않는다(아무도 main을 호출하지 않음 — 역방향 금지).

### 3.2 에이전트 (`agent.py`, `prompts.py`)
- `create_agent(model, tools, system_prompt, checkpointer=InMemorySaver())`, `config={"configurable": {"thread_id": session_id}, "recursion_limit": N}`.
- 모델: `LLM_MODEL_MAIN` 기본 **`claude-sonnet-4-6`** (결정 2026-11-24, 모든 agent 동일). 샘플링 파라미터·강제 tool_choice는 쓰지 않는다(나중에 5.5 계열로 바꿔도 깨지지 않게).
- 시스템 프롬프트 구성 (정적 → 캐시 친화, 날짜만 끝에):
  1. 역할과 하지 않는 일
  2. **라우팅 기준** (툴 docstring과 중복되지 않게 판단 순서만)
  3. **지시문 작성 규칙**: 대화 history를 넘기지 않으므로 지시문만 읽고 이해 가능해야 함 / 지칭어·상대 날짜 풀기 / 업무 용어는 그대로 / 사용자의 짧은 답("지난주")만 보내지 말고 원래 질문과 합친 완결 지시문
  4. **결과 전달 규칙**(design-decision 5.4): 수치·결론 변경 금지, 가정·한계 누락 금지, 결과에 없는 해석 추가 금지, 한 agent 결과만으로 답이 되면 형식만 다듬기, 코드는 다시 쓰지 않고 산출물 ID로 안내
  5. **오류 처리 규칙**: `[정보 부족]` → 실패가 아님, 후보를 포함해 사용자에게 질문 / `[처리 불가]` → 거절 사유 안내 / `[시스템 오류]` → 지시문을 고쳐 1회 재시도하거나 사과
  6. 오늘 날짜

### 3.3 툴 (`tools.py`) — 3개, 각 툴은 얇은 래퍼
```python
call_db_agent(task: str) -> str
call_analysis_agent(task: str) -> str
call_codegen_agent(task: str, refs: list[str] = []) -> str   # refs: analysis_id / result_id
```
공통 동작(코드):
1. 상한 검사(3.5) → 초과면 호출하지 않고 안내 문자열 반환
2. `call_agent(target, task, refs)` — trace_id 그대로, depth+1 (contracts.client)
3. **호출 기록**: `Step(agent, task, status, elapsed_ms, artifacts)`를 요청 상태에 추가 → 응답 `steps`
4. **산출물 등록**: 응답의 artifacts를 세션 저장소에 기록(3.4)
5. `format_for_llm(resp)` 문자열 반환 (오류 종류 접두어 포함)
6. `refs`는 저장소에 실제로 있는 ID인지 확인(`store`) — 없는(만료·환각) ID면 호출 전 차단하고 "다시 분석 필요" 안내

**docstring 소유권**(원본 architecture-guide 4장): 호출당하는 agent 쪽이 작성. `agents/{db,analysis,codegen}_agent/TOOL_DOC.md`에 두고 main이 읽어 툴 설명으로 사용.
- 포함 내용: 언제 쓰는지 / 언제 쓰면 안 되는지 / task 작성법 / 예시 1~2개
- DB는 실제 동작 기준으로 지금 작성. 분석·codegen은 설계 기준 초안 → 해당 agent 완성 시 갱신

### 3.4 대화 상태 (`session.py`)
- 메시지 기억: LangGraph `InMemorySaver` (프로세스 재시작 시 사라짐 — 데모 한정).
- **턴 기록**(원본 3-2 후속 질문): 세션별로 `{턴, 보낸 지시문, 대상 agent, 산출물 ID·요약}`를 별도 보관.
  - 매 턴 사용자 메시지 앞에 "[이 대화의 산출물] tr-..-a1: 원인 ETCH-02/CH-B …" 요약을 붙여 LLM이 ID를 정확히 재사용하게 함 (긴 대화에서 툴 결과가 밀려나도 유지)
  - 저장소 만료(result 24h)로 ID가 사라졌으면 목록에서 빼고 재조회 유도
- 대화 길이: 최근 N턴(기본 20)만 모델에 전달. 요약은 범위 밖.

### 3.5 한계·폭주 제어 (코드로 강제, 원본 6·7장)
| 항목 | 값 | 환경변수 |
|---|---|---|
| 요청당 하위 agent 호출 | 4회 | `MAIN_MAX_SUBCALLS` |
| `recursion_limit` | 12 | `MAIN_RECURSION_LIMIT` |
| 같은 질문 되묻기 | 2회 초과 시 "기간·대상을 포함해 다시 질문" 안내 후 종료 | `MAIN_MAX_CLARIFY` |
| 요청 시간 예산 | 540초 (웹 타임아웃 600초 전에 자가 응답) | `MAIN_REQUEST_BUDGET` |
| 하위 호출 타임아웃 | db 60 / 분석 180 / codegen 240 (contracts) | — |
| 재시도 | 연결 실패 1회는 client가, **지시문을 고친 재시도는 main이 1회** (원본 7장 제안 채택). 하위 agent 내부 루프와 중복 안 됨 | — |

### 3.6 후처리 (`postprocess.py`) — 전달 왜곡 방지
- **산출물 목록**: 이번 턴에 생긴 artifacts를 응답에 그대로 첨부 (웹이 버튼으로 표시).
- **수치 대조 검사**: 최종 답변에 나온 숫자(소수·% 포함)가 이번 턴 툴 결과 문자열에 있는지 코드로 확인.
  - 1차: 불일치 시 로그(`number_mismatch`)만. 평가에서 빈도 확인 후 "불일치 시 원문 표를 덧붙임"으로 강화할지 결정.
- **코드 원문 보존**: codegen 결과는 요약+artifact_id만 답변에 넣고, 코드는 산출물 뷰어에서 원문으로 본다 (LLM이 코드를 옮겨 적지 않음).
- **부분 실패**(원본 8장 기본안): 성공한 결과는 전달하고 실패한 단계는 사유와 함께 명시.

### 3.7 로그
- `log_event("main", "summary", trace_id, session_id, route=[agent 순서], subcalls, clarify_count, llm_calls, tokens, elapsed_s, status)`
- 라우팅 판단을 항상 남김 → 오판 사례 수집(원본 2장).
- 사용자 원문은 로그에 남기되 하위 agent로는 지시문만 간다.

---

## 4. 파일 구조

```
agents/main_agent/
├─ plan.md
├─ __main__.py        # python -m agents.main_agent → :3700
├─ server.py          # /chat, /health
├─ agent.py           # create_agent + checkpointer
├─ prompts.py         # 시스템 프롬프트
├─ tools.py           # call_db/analysis/codegen (+기록·상한·refs 검증)
├─ session.py         # 턴 기록, 산출물 레지스트리, 되묻기 카운터
├─ state.py           # 요청 1건 상태(steps, subcalls) contextvar
├─ postprocess.py     # 수치 대조, 산출물 첨부
└─ settings.py
agents/{db,analysis,codegen}_agent/TOOL_DOC.md   # 각 agent가 소유하는 툴 설명
tests/main_agent/     # 가짜 LLM + 가짜 하위 agent(httpx MockTransport)
eval/main_eval.yaml + eval/run_main_eval.py
scripts/run_all.ps1   # db(실제) → analysis/codegen(mock 또는 실제) → main → web
```

---

## 5. 작업 순서

| # | 작업 | 완료 기준 |
|---|---|---|
| M0 ✅ | **평가셋** `eval/main_eval.yaml`: 19개 시나리오·24턴 (단일 14 + 다중 턴 5개: 분석→"그 분석으로 코드", "그 설비 A챔버는?", 되묻기→짧은 답, "그 Lot", "그중 제일 낮은 챔버"). `python -m eval.run_main_eval`이 `/chat`으로 보내 `eval/main_grade.py`로 채점 | 지표: 턴/시나리오 통과율, 라우팅, 되묻기·거절, 지시문 자기완결성, ID 전달, 답변 내용, 숫자 보존, 응답 시간. 채점 테스트 8개 통과 |

**/chat 응답의 `steps` 형식 (평가기와의 약속)**: `{agent, task, refs, status, output, artifacts, elapsed_ms}` — `task`는 하위로 보낸 지시문 원문, `refs`는 넘긴 산출물 ID, `output`은 LLM에게 돌려준 문자열(숫자 보존 검사용). M1의 `tools.py`가 이 형식으로 기록한다.
| M1 ✅ | `TOOL_DOC.md` 3개 + `tools.py` + `state.py` (LLM 없음) | 가짜 하위 agent로: trace_id 전달, steps 기록, 상한 초과 차단, 없는 refs 차단 |
| M2 ✅ | `session.py` | 산출물 등록·만료 제외, 직전 지시문 메모, 되묻기 카운터 테스트 |
| M3 ✅ | `prompts.py` + `agent.py` + `server.py` + `__main__.py` | 가짜 LLM으로 `/chat` 전체 경로 테스트(패턴 A·D, 다중 턴 메모, 되묻기, 잡담, 예외). M1~M3 테스트 13개. 미구현: 대화 길이 자르기(최근 20턴) — 데모 대화가 짧아 보류 |
| M4 ✅ | 실제 LLM 연결 → **기준선 측정** (DB 실제, 분석·codegen mock) | 아래 결과. 웹 화면 "Main agent 연결됨" 전환·동작 확인, 답변의 마크다운 표·제목 렌더링 추가 |

**M4 결과** (2026-11-25, `claude-sonnet-4-6`, 19개 시나리오·24턴 × 1회)

| 지표 | 기준선 (`main_baseline_m4_*`) | 수정 후 (`main_m4_fix1_*`) |
|---|---|---|
| 턴 통과 | 79.2% (19/24) | **95.8% (23/24)** → 채점기 수정 후 S5 재측정 통과 = 24/24 |
| 시나리오 통과 | 15/19 | 18/19 (→ 19/19) |
| 라우팅 | 95.8% | 100% |
| 지시문 자기완결성 | 11/13 | 13/13 |
| 되묻기 · 거절 · ID 전달 | 3/3 · 1/1 · 2/2 | 동일 |
| 응답 p50 / p95 | 14.2초 / 35.3초 | 13.8초 / 25.7초 |

기준선 실패 원인과 수정:
1. **"지난주" 요일 계산 오류**(11-17~23으로 계산) → `dates.py`가 날짜 표를 코드로 계산해 프롬프트에 주입
2. **Main이 기간을 지어 넣음**("패드 언제 교체했어?"에 "최근 7일" 추가) → "기간을 지어 넣지 않는다" 규칙
3. **숫자 반올림**(13.6911→13.69) → DB가 집계값을 소수 2자리로 반환하도록 `fab_schema.yaml` 규칙 추가 (Main의 반올림 금지는 유지)
4. **mock 한계 + Main 월권**(codegen이 정보 부족을 주자 Main이 사양을 직접 작성) → mock 응답 추가, "전문 에이전트가 못 끝낸 일을 대신 하지 않는다" 규칙
5. 채점기: 단위 붙은 숫자(14.0W) 인식, 같은 세션 앞 턴의 숫자 재언급 허용

주의: 1회 측정이라 편차는 미확인. 분석·codegen은 mock이므로 내용 품질·실제 지연은 미검증.
| M5 | 다중 턴: 후속 질문·ID 재사용·되묻기 상한 | 다중 턴 문항 통과 |
| M6 | `postprocess.py` 수치 대조 + 부분 실패 문구 | 불일치 로그 집계, 실패 섞인 시나리오 테스트 |
| M7 | `scripts/run_all.ps1`, 문서 (모델 비교는 필요할 때만) | 한 번에 전체 기동 |

mock 주의: 분석·codegen mock은 **지시문의 키워드**로 응답을 고른다. main이 지시문을 풀어 쓰면 키워드가 달라질 수 있으므로, M4에서 매칭이 안 되면 mock 매칭 규칙을 넓힌다(평가를 mock에 맞추지 않는다).

---

## 6. 평가 지표 (M0)

| 지표 | 채점 방법 |
|---|---|
| 라우팅 정확도 | 응답 `steps`의 agent 순서 == 문항의 `expected_route` |
| 되묻기 정확도 | 정보 부족 문항에서 하위 호출 후(또는 없이) 사용자에게 질문으로 끝났는가, 후보값이 포함됐는가 |
| 지시문 자기완결성 | 다중 턴 문항에서 하위로 간 `task`에 풀린 값(날짜·설비 ID)이 들어 있고 지칭어("그", "아까")가 없는가 — 문항별 `must_contain` / `must_not_contain` |
| ID 전달 | D 패턴에서 codegen 호출의 `refs`에 직전 분석의 `analysis_id`가 있는가, 분석을 재실행하지 않았는가 |
| 수치 보존 | 최종 답변의 숫자가 하위 결과에 모두 존재 (불일치 0) |
| 거절 | 쓰기·변경 요청에 거절 안내로 끝났는가 |
| 응답 시간·LLM 호출·토큰 | summary 로그 |

DB 평가 때의 교훈 반영: 문항이 모호해서 틀린 것과 agent가 틀린 것을 구분해 기록하고, 측정 중 고친 문항은 표시한다.

---

## 7. 이 프로젝트에서 정한 값

| 항목 | 값 |
|---|---|
| 라우팅 방식 | 암묵적(LLM이 툴 설명 보고 선택). 오판이 잦으면 명시적 분류 단계 검토 |
| 되묻기 vs 기본값 | 하위 agent의 판단을 따른다(DB: 기간 없으면 최근 7일 + 가정). main은 스스로 기본값을 만들지 않고, `[정보 부족]`만 사용자에게 묻는다 |
| 재시도 계층 | main (지시문을 고쳐 1회) |
| 부분 실패 | 성공분 전달 + 실패 사유 명시 |
| 대화 기억 | 메모리(재시작 시 초기화), 최근 20턴 |
| 인증·rate limit | 데모 범위 밖 (127.0.0.1에서만 사용) |
| 진행 스트리밍 | 6단계로 미룸. 지금은 응답의 `steps`로 호출 흐름 표시 |
| 시간 예산 | 요청 540초. 하위 호출 타임아웃 = min(agent 기본값, 남은 예산 − 답 작성 45초), 남은 시간 20초 미만이면 호출 안 함 (B40, `docs/main_fixes_plan.md`) |
| 동시 요청 | 같은 세션은 한 번에 하나 — 처리 중이면 즉시 "처리 중" 안내 (B41) |
| 화면 ↔ Main | 접수·조회 — `POST /chat/submit` 즉시 요청 번호, 작업 스레드 8개(`MAIN_WORKERS`), 결과는 `contracts/results`. 동기 `/chat`은 평가용 유지 (B42, `docs/async_chat_plan.md`) |
| 답 머리 | 첫 문단 = 핵심 1~3문장(프롬프트), 응답에 `limits`(못 한 것·가정)·`freshness`(기준일·데이터 반영 시각) — 코드로 (T1, `docs/answer_header_plan.md`) |

---

## 8. 리스크

| 리스크 | 대응 |
|---|---|
| mock으로는 분석·codegen의 실제 응답 형식·지연을 못 봄 | 계약(`AgentResponse`)과 결과 구성(결론/수치/근거/한계)만 의존. 실제 agent 완성 후 M4·M7 재측정 |
| main이 수치를 바꿔 씀 | 프롬프트 규칙 + 수치 대조 검사(코드) |
| 단순 조회를 분석으로 보내는 오판(지연·비용) | 툴 docstring의 사용/비사용 기준, 라우팅 로그로 사례 수집 |
| 지시문에서 조건이 빠짐(정보 손실) | 자기완결성 지표, 턴 기록의 이전 지시문을 맥락으로 제공 |
| 환각된 analysis_id 전달 | 툴이 저장소에서 존재 확인 후 차단 |
| Sonnet 4.6 지연: DB 호출 1번이 16~21초 → main 경유 시 더 길어짐 | 요청당 하위 호출 상한(4회)과 540초 예산 안에서 평가로 확인. 느리면 프롬프트 캐싱·DB 구조화 단계 모델 조정 |
