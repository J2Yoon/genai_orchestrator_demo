# DB agent 개발 계획 (2단계)

상위 계획: [`../../plan.md`](../../plan.md) 2단계 / 설계: [`../../AGENT_DESIGN.md`](../../AGENT_DESIGN.md) 5.2장
참고 원본: `orchestrator/repos/agent-db/` (CLAUDE.md, `docs/db-agent-performance-plan.md`),
`agent-contracts/docs/db-agent-workflow-migration-plan.md`, `clarification-flow.md`, `result-store-spec.md`

> 원본 문서의 **"미결정"** 항목은 이 프로젝트(1인 데모)에서 아래 6장에 값을 정했다. 모두 설정값(환경변수)으로 바꿀 수 있게 구현한다.

---

## 1. 역할

| 한다 | 안 한다 |
|---|---|
| 요청 구조화, 스키마·용어 확인, 조건값 probe, SQL 생성·검증·실행, 큰 결과 저장 후 `result_id` 반환 | 데이터 해석, 다른 에이전트 호출, 쓰기 |

- 호출자: main(depth 1), 분석·codegen(depth 2). `:3701`, `127.0.0.1` 전용.
- 무상태. 정보가 부족하면 추측하지 않고 `missing_info`로 반환(후보값 포함).
- **원칙(원본 performance-plan 3-1): LLM은 판단하고 쓰고, 코드는 확인하고 막는다.** LLM 출력이 다음 단계로 넘어가도 되는지는 항상 코드가 결정한다.

---

## 2. 전체 흐름

원본 performance-plan 작업 2의 구조 그대로: **핸들러에서 에이전트보다 먼저 구조화 LLM을 호출**하고, 빠진 정보가 있으면 에이전트를 아예 부르지 않는다.

```
POST /v1/invoke (task, trace_id, depth)
   │
   ▼
① 요청 구조화  ── LLM 1회 (with_structured_output → StructuredRequest)
   │              입력: task + fab_ontology.yaml + fab_schema.yaml + 오늘 날짜
   │
   ├─ 코드 판정: request_type == "write"/"forbidden"  → not_allowed 반환
   ├─ 코드 판정: missing 비어있지 않음              → probe로 후보값 채워 missing_info 반환
   │
   ▼
② SQL 에이전트 (LangChain create_agent, 자유 루프, recursion_limit)
   │   입력: 구조화 결과를 붙인 지시문 + yaml 2개(시스템 프롬프트에 주입)
   │   툴: list_tables / describe_table / probe_values / run_template / run_sql
   │   - run_sql 내부에서 ④정적검증 ⑤실행 ⑥결과점검(규칙) 을 코드로 강제
   │   - 실패 시 오류 종류별 안내 문자열 반환 → LLM이 ⑦수정
   │
   ▼
③ 결과 정리 (코드)
   - 마지막 성공 run_sql 결과 사용 (LLM이 숫자를 옮겨 쓰지 않게)
   - ≤50행: result에 표(CSV)로 / >50행: Parquet 저장 + result_id + 요약 + 샘플 3행
   - result 첫 줄에 "적용 조건 요약", 기본값을 썼으면 "가정" 줄 추가
   - SQL 원문은 응답에 넣지 않음(로그에만)
```

> 고정 워크플로(LangGraph) 전환은 하지 않는다(원본 규칙: decisions 결정 후에만). 대신 ①과 ③을 코드로 분리해 두면 나중에 그대로 노드가 된다.

---

## 3. 구성 요소

### 3.1 지식 파일 (프롬프트 입력)
원본 규칙: **"원본은 yaml 파일. 실행 시 읽어 프롬프트에 넣고, 프롬프트 문자열에 복사하지 않는다."**

| 파일 | 상태 | 내용 |
|---|---|---|
| `mock_data/ontology/fab_ontology.yaml` | 있음 | 동의어, 센서·단위, 결함·Bin 코드, 수율 계산 규칙, 시간 표현, 쿼리 템플릿 |
| `mock_data/ontology/fab_schema.yaml` | **신규** | 테이블·컬럼 설명, 조인 관계(키), 컬럼별 `probe: true/false`, `sensitive: true/false`, 값 예시, 흔한 함정(예: track_in은 문자열 비교 시 상한 `<` 사용) |

- `knowledge.py`가 시작 시 두 파일을 읽어 캐시(파일 수정 시각이 바뀌면 다시 읽음).
- 테이블 15개라 **전체 스키마를 매번 넣는다**(원본 migration-plan 4장: 테이블이 적으면 전체 투입). 스키마 선택 단계는 두지 않음.
- 실제 DB(PRAGMA)와 yaml이 다르면 시작 시 경고 로그 + 테스트에서 실패(스키마 불일치 방지).

### 3.2 ① 요청 구조화 (`structurer.py`)
독립 함수 `structure(task: str, today: date) -> StructuredRequest`. 에이전트와 분리해 단위 테스트·평가 가능.

```python
class StructuredRequest(BaseModel):
    request_type: Literal["lookup", "aggregate", "write", "forbidden"]
    metric: str | None            # 예: "수율(die 합계 기준)", "알람 이력"
    target: dict[str, list[str]]  # {"lot_id": [...], "eqp_id": [...], "chamber": [...], "product_id": [...]}
    period: dict | None           # {"start": "2026-11-16", "end": "2026-11-22"} (end 포함)
    filters: list[str]            # 자연어 조건
    group_by: list[str]
    output: Literal["rows", "summary"]
    assumptions: list[str]        # 기본값 적용 내역
    missing: list[str]            # 빠진 항목 (전부 한 번에)
    probe_needed: list[dict]      # 후보값이 필요한 컬럼 {"table","column"} → 코드가 probe
    condition_summary: str        # "2026-11-16~22, ETCH-02 CH-B, ETCH_GATE 기준"
```

- 모델: `LLM_MODEL_DB_STRUCTURER` (기본 `claude-haiku-5-5`). `ChatAnthropic(...).with_structured_output(StructuredRequest)`.
- 용어 해석은 DB 책임(원본 4-1): "B챔버"→`CH-B`, "식각"→`ETCH_GATE`, "지난주"→날짜 범위. 매칭 안 되는 용어는 추측하지 않고 `missing`.
- **코드 검증**: 날짜 형식·범위가 데이터 기간 안인지, `target`의 ID가 실제로 존재하는지(존재 안 하면 probe 후보와 함께 `missing_info`).
- 기본값 방침(6장): 기간 미지정 → 조회는 최근 7일, `assumptions`에 기록. 지표 자체가 모호하면 되묻기.

### 3.3 툴 (`tools.py`)
모든 툴은 첫 줄에서 안전장치를 거치고, 실패를 예외가 아닌 **LLM이 읽을 문자열**로 반환. docstring은 "언제 쓰는지 / 언제 쓰지 않는지 / 입력 예시"를 포함(원본 4장 docstring 원칙).

| 툴 | 입력 | 출력 | 비고 |
|---|---|---|---|
| `list_tables()` | - | 테이블명 + 한 줄 설명 | yaml 기준 |
| `describe_table(table)` | 테이블명 | 컬럼, 타입(PRAGMA) + yaml 설명·조인키·예시값 | 허용 테이블만 |
| `probe_values(table, column, search=None, limit=20)` | | 고유값(빈도순) 또는 LIKE 검색 결과, 날짜 컬럼이면 min/max | `probe: false`·민감 컬럼 거부. **요청당 8회 상한** |
| `run_template(name, params)` | 템플릿명, 파라미터 | `run_sql`과 동일 | yaml `query_templates`(sensor_meta, chamber_yield 등). 정형 질의는 LLM SQL 생략 |
| `run_sql(sql)` | SELECT 1문 | 건수·컬럼·샘플 N행 또는 오류 안내 | 아래 3.4 파이프라인 |

probe docstring에 원본 작업 1-1 문구를 그대로 반영:
- "SQL의 WHERE에 문자열·코드값을 넣기 전에 그 값이 실제로 있는지 이 툴로 확인한다."
- "결과가 0건이면 조건에 쓴 값을 이 툴로 다시 확인한다."

### 3.4 `run_sql` 내부 파이프라인 (`sql_guard.py`, `executor.py`) — 전부 코드
| 단계 | 내용 | 실패 시 반환(오류 종류) |
|---|---|---|
| ④ 정적 검증 | `sqlglot.parse(sql, read="sqlite")` → 정확히 1문, `exp.Select`(WITH 포함)만, 쓰기/DDL/PRAGMA/ATTACH 노드 금지, 참조 테이블 ⊆ 허용 목록, 민감 컬럼 금지, LIMIT 없으면 `LIMIT 5001` 주입(5000 초과 판정용) | `safety` → **수정 없이 즉시 not_allowed 종료** / `syntax` |
| ⑤ 실행 | `sqlite3.connect("file:...?mode=ro", uri=True)` (read-only 이중 방어), `progress_handler`로 30초 타임아웃 | `no_such_column/table` → describe_table 재확인 안내 / `timeout` → 범위 축소 안내 |
| ⑥ 결과 점검(규칙) | 0건 → "조건값을 probe로 확인하라"(1회 한정) / 5000행 초과 → 범위·집계 요청 안내 / 집계 질문인데 1:N 조인 의심(group_by 키 중복) 경고 | `empty` / `too_many` |

- 실행 성공 결과는 요청 컨텍스트(`RequestState`)에 보관 → ③ 결과 정리가 LLM 출력이 아닌 **실제 DataFrame**으로 응답을 만든다.
- 모든 시도(SQL, 오류 종류, 소요시간)는 `RequestState.attempts`에 쌓여 로그로.

### 3.5 ⑦ 수정 루프 (원본 작업 3)
- `create_agent` 안에서 LLM이 툴 오류 문자열을 보고 고친다. 오류 문자열에 **이전 시도 SQL 전부 + 오류 원문 + 종류별 다음 행동**을 담는다.
- 상한(코드): `run_sql` 실패 누적 **2회 초과** 시 툴이 "더 시도하지 말고 종료" 반환, 핸들러가 마지막 오류로 `system` 응답.
- 시간 예산(코드): 요청 시작부터 **50초** 경과 시 툴이 즉시 종료 신호 → 호출자 60초 타임아웃에 잘리기 전에 스스로 응답(원본 4-1).

### 3.6 ③ 결과 정리 (`responder.py`)
```
[조건] 2026-11-16~22, ETCH_GATE, ETCH-02 CH-B
[가정] 제품 미지정 → 전 제품 포함          (있을 때만)
152행, 컬럼: wafer_id, ... / 샘플 3행 ...   (>50행이면 result_id 첨부)
```
- **응답 형식 규칙(평가기와의 약속)**: 50행 이하 결과는 `result` 안에 ```` ```csv ```` 코드 블록으로 넣는다. 50행 초과는 `artifacts`에 `kind="result"`로 `result_id`를 넣는다. 평가기(`eval/compare.py`)는 이 둘 중 하나에서만 결과 표를 읽는다.
- 재시도·LLM 호출·토큰은 요청 종료 시 `log_event("db", "summary", trace_id, attempts, llm_calls, input_tokens, output_tokens)`로 남긴다(평가 지표용).
- 숫자 요약 한 줄이 필요하면 LLM 최종 메시지를 쓰되, **코드가 DataFrame과 대조 가능한 값만** 허용(불일치 시 LLM 요약 버리고 표만).

### 3.7 진행 이벤트·로그
- 로그: `log_event("db", step, trace_id, ...)` — 구조화 결과, 각 툴 호출(SQL 포함), 시도 이력, 최종 상태. `missing_info`는 실패 로그 제외.
- 진행 이벤트(`emit`)는 6단계에서. 지금은 툴 첫 줄에 `emit` 자리만 둔다(no-op).

---

## 4. 파일 구조

```
agents/db_agent/
├─ plan.md            # 이 문서
├─ __main__.py        # python -m agents.db_agent → serve("db", handle)
├─ handler.py         # handle(req): 구조화 → 판정 → 에이전트 → 정리
├─ structurer.py      # ① StructuredRequest + structure()
├─ agent.py           # ② create_agent(model, tools, system_prompt)
├─ prompts.py         # 시스템 프롬프트 틀 (yaml은 knowledge.py가 끼워 넣음)
├─ knowledge.py       # yaml 로드·캐시·스키마 대조
├─ tools.py           # 5개 툴 (RequestState를 contextvar로 공유)
├─ sql_guard.py       # ④ sqlglot 정적 검증 + LIMIT 주입
├─ executor.py        # ⑤ read-only 실행, 타임아웃, ⑥ 규칙 점검
├─ responder.py       # ③ 결과 정리, result_id 저장
└─ settings.py        # 상한·예산·기능 on/off 환경변수
tests/db_agent/
├─ test_sql_guard.py  # 위험 쿼리 30종 (쓰기, DDL, 다중문, PRAGMA, ATTACH, 비허용 테이블, 주석 우회 …)
├─ test_executor.py   # 타임아웃, read-only, 0건/과다
├─ test_tools.py      # probe 상한, 민감 컬럼 거부, 템플릿
├─ test_structurer.py # LLM 호출 부분은 가짜 모델로 → 코드 판정 로직만
└─ test_handler.py    # 가짜 LLM으로 전체 경로(정상/missing/not_allowed/재시도 초과)
eval/db_eval.yaml + eval/run_db_eval.py   # 작업 0
```

---

## 5. 작업 순서 (원본 performance-plan 3장 + migration-plan 5장 2단계 "코드 먼저")

| # | 작업 | 원본 근거 | 완료 기준 |
|---|---|---|---|
| D0 ✅ | **평가셋** `eval/db_eval.yaml` 30문항(쉬움 10 / 중간 10 / 어려움 5 / 거부·정보부족 5), 각 문항에 정답 SQL. 실행 결과로 비교(행 순서 무시) | 작업 0 | `python -m eval.run_db_eval [--repeat 3] [--only ..] [--label ..]` 한 번에 지표 출력, `eval/results/`에 저장. 채점 로직 테스트 34개 통과. 평가 문항은 few-shot에 쓰지 않음 |
| D1 ✅ | `fab_schema.yaml` 작성 + `knowledge.py` + DB와 대조 테스트 | migration 4장 | 테이블·컬럼 불일치 0 |
| D2 ✅ | `sql_guard.py`, `executor.py` (LLM 없음) | migration 5장 2단계 | 위험 쿼리 30종 전부 차단, read-only 쓰기 시도 실패 확인, 평가 정답 SQL 25개 전부 통과 |
| D3 ✅ | `tools.py` 5종 + `state.py`(요청 상태) + 상한·예산 | 작업 1-1 | probe 상한·search 필수·민감 컬럼·템플릿·재시도 상한·0건 재확인·시간 예산 테스트 통과 (D1~D3 테스트 52개) |
| D4 ✅ | `agent.py` + `prompts.py` + `responder.py` + `handler.py` (구조화 없이 먼저) → **기준선 측정** | 작업 0 | 기준선: `eval/results/db_baseline_d4_*.json` (아래) |

**D4 기준선** (2026-11-24, `claude-haiku-5-5`, 30문항 × 3회, 구조화 없음)

| 지표 | 값 | 비고 |
|---|---|---|
| 결과 정확도 | 89.3% (67/75) → **93.3%** (70/75) | H02 문항 모호성 수정 후 재측정 3/3 반영 |
| 실행 성공률 | 100% | |
| 올바른 거부율 | 93.3% (14/15) | R03 "수율 보여줘" 1회를 기본값으로 조회 |
| 평균 재시도 | 0 | |
| 응답 시간 p50 / p95 | 3.4s / 8.5s | 60초 예산 대비 여유 |
| 요청당 LLM 호출 / 입력 토큰 | 2.6회 / 약 25.6K | 지식 yaml이 매 호출 입력 → D5 이후 프롬프트 캐싱 검토 |
| 일관성 | 90% | |

남은 오답: M08 3/3(“설비별 PM 횟수”를 설비·챔버별로 묶음 — 해석 차이), E04·H01 각 1회(H01은 건수 대신 웨이퍼 목록 반환), R03 1회.
| D5 ✅ | `structurer.py` + 핸들러 분기 | 작업 2 | 정보부족 문항 전부 missing_info(후보값 포함), 정확도 기준선 이상 |

**D5 결과** (2026-11-24, 구조화 on, 30문항 × 3회) — `eval/results/db_d5_structurer_*.json`

| 지표 | D4 기준선 | D5 | 비고 |
|---|---|---|---|
| 결과 정확도 | 93.3% | **94.7%** (71/75) | M03 1회는 yaml 함정 추가 후 재측정 3/3 |
| 올바른 거부율 | 93.3% | **100%** | R03·R04·R05 모두 후보값 포함 missing_info, 에이전트 호출 없이 반환 |
| 일관성 | 90% | **96.7%** | |
| 응답 시간 p50 / p95 | 3.4s / 8.5s | 6.3s / 13.3s | 구조화 LLM 1회 추가 비용. 60초 예산 안 |
| LLM 호출 / 입력 토큰 | 2.6 / 25.6K | 3.3 / 31.9K | yaml이 구조화·에이전트 양쪽에 들어감 → 캐싱 후보 |

M08: 기간 없는 "설비별 PM 횟수"에 기본값(최근 7일) 적용 → **결정(2026-11-24): 최근 7일 기본값 유지**, 평가 정답을 7일 기준으로 수정 → 재측정 3/3.
→ 문항별 재측정 반영 시 정확도 **약 98.7%** (74/75, 남은 오답 없음·M03 1회는 yaml 보완 후 3/3). 전체 재실행은 다음 측정 때.
| D6 ✅ | 수정 루프 상한·시간 예산 (D3에서 대부분 구현) + 오류 종류별 테스트 | 작업 3 | 문법·없는 컬럼·없는 테이블·시간초과·행 초과·안전위반·예산초과 경로 테스트. **버그 수정**: 오타 SQL(`SELEC`)·오타 테이블명이 '안전 위반'으로 거부되던 것을 수정 가능한 syntax / no_such_table로 분리 (쓰기·DDL·시스템 테이블은 계속 즉시 거부) |
| D7 ✅ | `responder.py` + result_id + 조건 요약 (D4에서 구현) | result-store-spec | 50/51행 경계, SQL 비노출, 상위 eval A01~A05 실제 agent로 통과. **수정**: "언제 ~했어?" 질문에 기간 기본값 미적용, [조건]/[가정]은 실제 적용 조건만 |

**D7 최종** (2026-11-24, 30문항 × 3회) — `eval/results/db_d7_final_*.json`

| 지표 | D4 | D5 | **D7 최종** |
|---|---|---|---|
| 결과 정확도 | 93.3% | 94.7% | **100%** (75/75) |
| 올바른 거부율 | 93.3% | 100% | **100%** |
| 일관성 | 90% | 96.7% | **100%** |
| 응답 p50 / p95 | 3.4s / 8.5s | 6.3s / 13.3s | 6.0s / 12.4s |
| LLM 호출 / 입력 토큰 | 2.6 / 25.6K | 3.3 / 31.9K | 3.2 / 31.9K |

주의: 평가셋 30문항 중 H02(문항 모호)·M08(기본값 정책)은 측정 중에 고쳤다. 같은 문항으로 계속 다듬으면 점수가 실제보다 높게 나오므로(과적합), 분석·Main 연동 때 **새 문항을 추가**해 재확인한다. 실제 LLM은 평가 중 재시도 0회 — 수정 루프는 단위 테스트로만 검증됨.

**모델 변경 후 재측정** (2026-11-24, `claude-sonnet-4-6`, 30문항 × 1회) — `eval/results/db_sonnet46_*.json`
정확도 96% (24/25) · 거부율 100% · 응답 p50 10.6초 / p95 20.8초 · LLM 호출 2.8회 · 입력 23.5K 토큰.
오답 1건(E05 "결함 유형 코드와 킬러 비율 목록")은 구조화 단계가 '허용되지 않은 정보'로 잘못 판정 → forbidden 정의를 "스키마 yaml에 없는 정보일 때만"으로 좁힘 → 재측정 2/2. Haiku 5.5 대비 응답이 약 1.8배 느림.

**남은 개선 후보 (이번 범위 밖)**: 입력 토큰의 대부분이 yaml 지식 → 프롬프트 캐싱으로 비용·지연 절감. 결과 점검 LLM(작업 4)·후보 투표(작업 5)는 현재 정확도로는 불필요.
| D8 | (선택) 결과 점검 LLM | 작업 4 | 기본 off. 평가로 효과 있을 때만 on |
| — | 후보 투표(작업 5), 캐시·통계(작업 6-3~6-5), 로그 개선 루프(작업 7) | | 이번 범위 제외 |

각 D 단계 후 `run_db_eval.py`를 돌려 수치가 나빠지지 않았는지 확인(원본 4장 "평가로 판단").

---

## 6. 이 프로젝트에서 정한 값 (원본 "미결정" → 데모 결정)

| 항목 | 값 | 환경변수 |
|---|---|---|
| 허용 테이블 | `schema.sql`의 15개 전부 | `DB_ALLOWED_TABLES` |
| 민감 컬럼 | 없음 (mock 데이터). 구조는 yaml `sensitive` 플래그로 지원 | — |
| 모호한 요청 | 기간 없는 이력·시계열 조회 → 최근 7일 기본값 + 가정 명시 (**확정 2026-11-24**). "전체 기간"이라고 하면 기간 조건 없음. 지표·대상 모호 → 되묻기 | `DB_DEFAULT_PERIOD_DAYS=7` |
| probe 상한 | 요청당 8회 | `DB_PROBE_LIMIT` |
| SQL 수정 재시도 | 2회 | `DB_MAX_RETRIES` |
| 시간 예산 | 쿼리 30초, 요청 전체 50초(호출자 60초) | `DB_QUERY_TIMEOUT`, `DB_REQUEST_BUDGET` |
| 행 상한 | 5000행 (초과 시 범위 축소 요청) | `DB_MAX_ROWS` |
| 응답 직접 포함 기준 | 50행 이하 | (store.SMALL_RESULT_ROWS) |
| 모델 | 구조화·SQL 에이전트 모두 `claude-sonnet-4-6` (결정 2026-11-24, 전 agent 통일. D4~D7 수치는 `claude-haiku-5-5`로 측정한 것) | `LLM_MODEL_DB_STRUCTURER`, `LLM_MODEL_DB` |
| `recursion_limit` | 20 | `DB_RECURSION_LIMIT` |
| 정보 부족 표시 | 계약 v1.1 `error_kind`/`missing` + `[정보 부족]` 접두어 병행 | — |
| 기능 on/off | 구조화 on, 0건 재확인 on, 결과 점검 LLM off | `DB_FEATURE_*` |

---

## 7. 리스크

| 리스크 | 대응 |
|---|---|
| Haiku가 복잡한 조인(공정 이력 × 수율 × FDC)을 틀림 | `run_template`로 자주 쓰는 패턴 제공, 평가 후 sonnet으로 상향 |
| "지난주" 같은 상대 날짜 오해 | 구조화 입력에 오늘 날짜(2026-11-24) 고정 주입, 코드가 범위 검증 |
| 수율을 `AVG(yield_pct)`로 계산 | yaml `aggregation_rule` + 프롬프트 규칙 + 평가 문항으로 감시 |
| track_in 문자열 범위 실수(11-23 포함/제외) | yaml 함정 항목에 명시, `period.end`는 포함 → 코드가 `< end+1일`로 변환 규칙 안내 |
| LLM이 결과 숫자를 잘못 옮김 | 응답 숫자는 코드가 DataFrame에서 생성 (3.6) |
| API 키 없이 테스트 | LLM 부분은 가짜 모델(FakeListChatModel 등)로 단위 테스트, 실제 호출은 평가에서만 |
