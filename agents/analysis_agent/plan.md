# 분석 agent 개발 계획

상위 계획: [`../../plan.md`](../../plan.md) / 설계: [`../../AGENT_DESIGN.md`](../../AGENT_DESIGN.md) 3.2·5.3장
참고 원본: `orchestrator/repos/agent-analysis/CLAUDE.md`, `docs/analysis-agent-improvement-notes.md`(분석 유형별 skill, 되묻기),
`agent-contracts/docs/multi-agent-design-decision.md` 5.3·5.4장, `result-store-spec.md`, `clarification-flow.md`

> 이 agent가 데모의 핵심이다: "지난주 수율 하락 원인"에서 **ETCH-02 / CH-B / RF_REFL_PWR**를 스스로 찾아내고,
> 코드 생성 agent가 쓸 인터록 임계치를 `analysis_id`로 남겨야 한다. 정답은 `mock_data/eval/ground_truth.json`(평가 전용, agent는 읽지 않음).

---

## 1. 역할

| 한다 | 안 한다 |
|---|---|
| 분석 계획, 필요한 데이터 정의, DB agent 호출, 계산(코드 툴), 해석, 내용 정리, 코드 생성용 값 저장(`analysis_id`) | 사용자와 대화, SQL 직접 실행, main·codegen 호출, 코드 생성 |

- 호출자: main(depth 1). 이 agent는 DB agent만 호출한다(depth 2). `:3702`, `127.0.0.1` 전용. 무상태.
- **계산은 LLM이 아니라 코드(pandas)로.** LLM은 무엇을 계산할지 정하고 결과를 해석한다.
- 반환 구성 고정(main이 의존): **결론 / 핵심 수치 / 근거 / 가정과 한계** + 산출물(`result`, `analysis`).

---

## 2. 전체 흐름

```
POST /v1/invoke (task, trace_id, depth=1)
   │
   ▼
① 분석 계획 ── LLM 1회 (구조화 출력 → AnalysisPlan)
   │   입력: task + skill 목록(이름·한 줄 설명) + 오늘 날짜
   │   출력: 질문 유형(skill), 대상·기간, 필요한 데이터 목록, 분석 자신에게 필요한 정보(비교 기준 등), missing
   ├─ 코드 판정: missing 있음 → DB를 한 번도 부르지 않고 missing_info 반환   (원본 improvement-notes 2장 1·2번)
   ▼
② 분석 에이전트 (create_agent, 자유 루프)
   │   툴: read_skill / call_db_agent / describe_data / run_python / search_docs / save_analysis
   │   - 선택한 skill 문서를 읽고 그 절차대로 데이터 요청 → 계산 → 근거 보강
   │   - DB가 [정보 부족]을 주면: 자기 지시문에 있으면 보완 재요청, 없으면 표시를 유지한 채 그대로 반환
   ▼
③ 결과 정리 (코드)
   - 최종 메시지의 4개 구획(결론/핵심 수치/근거/가정과 한계)이 모두 있는지 검사, 없으면 1회 보완 요청
   - **숫자 대조**: 최종 메시지의 숫자가 툴 결과(run_python·DB 출력)에 있는지 확인 → 없으면 1회 수정 요청, 그래도 남으면 응답에 표시
   - 산출물 첨부: 분석에 쓴 result_id, 저장된 analysis_id
```

---

## 3. 구성 요소

### 3.1 분석 skill (`skills/*.md`) — 원본 improvement-notes 1장
필요할 때만 꺼내 읽는 지침 문서. 시스템 프롬프트에는 **목록(이름 + 언제 쓰는지 한 줄)** 만 넣고, 본문은 `read_skill` 툴로 읽는다.

| skill | 언제 | 핵심 절차 |
|---|---|---|
| `root_cause_commonality` | "수율이 왜 떨어졌나", 원인 찾기 | 저수율 웨이퍼 정의 → step별 (설비, 챔버) 공통성(편중·수율 차·카이제곱) → 날짜별로 나눠 시작 시점 → 원인 후보 챔버의 센서 비교(같은 설비 다른 챔버, 이전 기간) → 결함 유형·맵 패턴·이벤트로 근거 보강 → 3개 이상 일치할 때만 "유력" |
| `sensor_threshold` | 인터록 기준 도출, 센서 드리프트 확인 | 정상 구간 정의(이상 구간·PM 직후 제외) → 정상 p99 / 평균+3σ = WARN, 불량 연관 구간 하한 = HOLD → 레시피 USL 이내 확인 → 과거 데이터로 사전 차단·오차단 수 계산 |
| `defect_pattern` | 결함 Pareto, 웨이퍼 맵 패턴, "스크래치가 왜 많았나" | 유형별 개수·비율 → 기저 수준 대비 증가 → 공간 패턴(EDGE r≥120 / CENTER / LINE) → 해당 검사 직전 공정의 설비 공통성 |
| `event_impact` | "이 알람/PM이 수율에 영향을 줬나" | 이벤트 전후 같은 설비·챔버 수율 비교, 같은 기간 다른 챔버를 대조군으로 → 차이가 산포 안이면 "영향 없음" |
| `yield_trend` | 추이·비교(해석 포함) | 일별·제품별 수율(die 합계), 제품 기준선 차이 감안 |

skill 하나의 구성(원본 그대로): 언제 쓰는지/쓰지 않는지 · DB에 요청할 데이터 형태(컬럼·기간·조건) · 계산 방법과 코드 예 · 결과 구성 · 흔한 함정.
- 흔한 함정 예: 수율은 die 합계로, 제품이 섞이면 제품별로, 공통성만으로 원인 확정 금지, 자동 해제 알람도 반복되면 근거, 시점이 안 맞는 이벤트는 제외.
- RAG 문서(`mock_data/rag_docs/`)와 역할 구분: skill = **분석 방법**, RAG = **도메인 지식**(설비 매뉴얼, 결함 가이드, 정책). skill은 SOP·Troubleshooting 문서 내용을 근거로 쓴다.
- 어떤 skill을 골랐는지 로그에 남긴다 → 오답 원인이 유형 선택인지 계산인지 구분.

### 3.2 ① 분석 계획 (`planner.py`)
```python
class AnalysisPlan(BaseModel):
    skill: Literal["root_cause_commonality", "sensor_threshold", "defect_pattern", "event_impact", "yield_trend"]
    question: str                 # 무엇을 밝힐 것인가
    target: dict                  # 제품·설비·챔버·공정·센서 (있는 것만)
    period: Period | None
    data_needs: list[str]         # DB에 요청할 데이터 (자연어, 구체적으로)
    assumptions: list[str]        # 적용한 기본값 (예: 기간 미지정 → 최근 14일)
    missing: list[str]            # 분석 자신에게 필요한데 없는 정보 포함, 한 번에 전부
```
- 기본값: 기간 없는 원인·추이 분석 → 최근 14일(설계 6장) + 가정 명시. 대상을 정할 수 없는 지칭어("그 챔버")나 무엇을 분석할지 불분명 → missing.
- 코드 판정으로 DB 호출 전에 반환 (에이전트를 부르지 않음).

### 3.3 툴 (`tools.py`)
| 툴 | 하는 일 | 코드로 강제 |
|---|---|---|
| `read_skill(name)` | skill 문서 본문 반환 | 목록에 있는 이름만 |
| `call_db_agent(task)` | DB agent 호출 (`contracts.client`, trace_id 그대로, depth+1) | **요청당 5회 상한**, 시간 예산. 결과는 항상 **data_id**로 등록: 큰 결과는 result_id 그대로, 50행 이하 인라인 표도 파싱해 저장 → 계산 툴이 같은 방식으로 읽음. LLM에는 요약(행 수·컬럼·샘플)만 |
| `describe_data(data_id)` | 컬럼·타입·행 수·기초 통계·앞 5행 | 읽기 전용 |
| `run_python(code)` | pandas 계산 실행. `load(data_id)`로 DataFrame을 읽고 `print`로 결과 출력. `save(df, "설명")`으로 가공 데이터를 새 result로 저장 | 별도 프로세스, 타임아웃 30초, 출력 길이 제한, 금지 import(AST 검사: os·subprocess·socket·requests 등), API 키 등 환경변수 제거, 저장소는 읽기 + `save`만 |
| `search_docs(query)` | `mock_data/rag_docs/` BM25 검색(헤딩 단위 청크) → 상위 3개 + doc_id | 근거 인용 시 doc_id를 답에 적게 함 |
| `save_analysis(record)` | `AnalysisRecord` 검증 후 저장 → analysis_id | 스키마 검증(warn ≤ hold ≤ USL 등), 센서·설비 이름이 실제 조회 결과에 등장했는지 대조 |

DB 요청문 규칙(시스템 프롬프트): 컬럼·기간·조건을 구체적으로, 상대 날짜는 실제 날짜로, 웨이퍼 단위 원자료가 필요하면 "웨이퍼별"이라고 명시, 5000행 상한을 넘지 않게 공정·설비·센서를 좁혀 요청.

### 3.4 계약 보강 (`contracts/analysis_schema.py`)
`AnalysisRecord`에 기본값 있는 선택 필드 추가(호환 변경):
```python
verdict: Literal["cause_found", "no_effect", "inconclusive"] | None = None
onset: str | None = None            # 이상 시작 시점 (YYYY-MM-DD)
skill: str | None = None
```
- `verdict`·`root_cause`·`onset`·`thresholds`가 구조화돼 있으면 **평가를 코드로 채점**할 수 있고, main·codegen도 문장을 해석하지 않아도 된다.

### 3.5 ③ 결과 정리 (`responder.py`)
```
결론: …
핵심 수치: …
근거: 1) 공통성 … 2) 센서 … 3) 결함 … 4) 이벤트 …   (RAG 인용은 doc_id)
가정과 한계: …
```
- 4개 구획 검사, 숫자 대조(main 평가에서 쓴 것과 같은 방식: 값으로 비교).
- `[정보 부족]`은 표시를 유지해 `error_kind=missing_info`로 반환. "분석 실패"로 바꾸지 않는다.
- summary 로그: skill, DB 호출 수, run_python 횟수, 토큰, 소요 시간, verdict.

### 3.6 시간·상한
| 항목 | 값 | 비고 |
|---|---|---|
| DB 호출 | 요청당 5회 | 보완 재요청 포함 |
| run_python | 요청당 12회, 1회 30초 | |
| `recursion_limit` | 40 | |
| 요청 시간 예산 | **270초** | 아래 참고 |
| 분석 호출 타임아웃(호출자 쪽) | 180초 → **300초로 상향** | `contracts.config.TIMEOUTS["analysis"]` |

**시간 문제**: Sonnet 4.6에서 DB agent 호출 1번이 10~20초다. 원인 분석은 DB 3~5번 + 계산 여러 번이라 180초에 못 들어올 가능성이 높다 → 타임아웃을 300초로 올리고(main 600초 안), 평가로 실제 시간을 잰다. 그래도 길면: DB 요청을 합치기(skill에 "한 번에 받을 데이터" 명시), DB agent 프롬프트 캐싱.

---

## 4. 파일 구조
```
agents/analysis_agent/
├─ plan.md, TOOL_DOC.md(초안 있음 → 완성 후 갱신)
├─ __main__.py, handler.py, planner.py, agent.py, prompts.py
├─ tools.py, state.py, settings.py, responder.py
├─ sandbox.py            # run_python 실행기 (별도 프로세스)
├─ sandbox_runner.py     # 자식 프로세스에서 도는 스크립트 (load/save 제공)
└─ skills/*.md           # 5개
rag/
├─ index.py              # rag_docs 청크·BM25 (codegen도 나중에 사용)
tests/analysis_agent/    # 가짜 LLM + 가짜 DB agent
eval/analysis_eval.yaml + eval/run_analysis_eval.py + eval/analysis_grade.py
```
추가 의존성: `scipy`(카이제곱 등 — sandbox에서 사용).

---

## 5. 작업 순서

| # | 작업 | 완료 기준 |
|---|---|---|
| A0 ✅ | **평가셋** `eval/analysis_eval.yaml` 11문항(원인 3 · 임계치 1 · 함정 2 · 비교 1 · Pareto 1 · 정상 구간 1 · 정보 부족 2) + `eval/analysis_grade.py` + `python -m eval.run_analysis_eval`. 구조화 산출물(verdict·root_cause·onset·thresholds)로 채점: 원인(step/설비/챔버), 센서, 시작 시점(±2일), 임계치 범위, 함정은 `no_effect`, 4개 구획, DB 호출 수, 소요 시간 | 채점 테스트 11개(문항 정답이 `ground_truth.json`과 일치하는지 포함). `AnalysisRecord`에 verdict·onset·skill 추가 완료. mock 분석 agent로 실행기 동작 확인 |

**분석 agent가 남겨야 하는 summary 로그 (평가기와의 약속)**: `log_event("analysis", "summary", trace_id, skill, db_calls, python_runs, number_mismatch, verdict, llm_calls, input_tokens, output_tokens, elapsed_s)`
| A1 ✅ | `rag/index.py` + `search_docs` (스키마 보강은 A0에서 완료) | 검색 테스트 5개. 한글↔영문 동의어 확장 추가("엣지 파티클"로 "Edge Particle" 문서를 찾게) |
| A2 ✅ | `sandbox.py` + `sandbox_runner.py` + `run_python`/`describe_data` | 테스트 15개: 금지 import·이름·dunder·파일 입출력 메서드 차단, API 키 비노출, 타임아웃, 출력 제한, load/save 왕복. `python -I`는 PYTHONIOENCODING을 무시해서 자식에서 UTF-8을 직접 지정 |
| A3 ✅ | `call_db_agent`(상한·data_id 등록·정보 부족 유지) + `save_analysis`(스키마 검증·이름 대조·ID 자동) + `state.py` | 테스트 10개. 분석 호출 타임아웃 180→300초 반영(`contracts.config`) |
| A4 ✅ | skill 5개 + `read_skill` | 테스트 8개: 필수 7개 구획, 평가 문항·정답 값(ETCH-02 등)을 skill에 넣지 않았는지 검사 |
| A5 ✅ | `agent.py` + `prompts.py` + `handler.py`(계획 단계 없이) → **기준선 측정** | 아래 결과 |
| A6 ✅ | `planner.py` (DB 호출 전 정보 부족 판정, skill·데이터 목록 미리 결정) | 테스트 4개. 실제 모델로 "그 챔버" → DB 0회로 missing_info 확인 |
| A7 ✅ | 결과 검사(4구획·숫자 대조) + 1회 수정 요청 + 미해결 숫자 '검증 메모' — `handler.py`에 구현(별도 responder 파일 없음) | 테스트 4개. 재평가 `analysis_a7_full_*` 진행 |
| (추가) ✅ | **차트**: `make_chart` 툴(요청당 2개, 값은 코드가 데이터에서 추출) → `chart` 산출물(계약 1.2.0) → 웹이 SVG로 그림(외부 라이브러리 없음). 모든 skill에 '차트' 항목(어떤 차트를 그릴지) 추가 | 테스트 9개, 브라우저에서 선·막대·기준선 렌더링 확인 |
| (추가) ✅ | **상관성 분석 skill** `sensor_correlation`: 센서↔수율 Pearson·Spearman, 챔버별로 나눠 착시 확인, 상관≠인과 원칙, 구간별 평균 수율 차트. 평가 문항 CR1 추가(12문항) | 계획 단계가 상관 질문에 이 skill을 고름(실제 모델 확인) |
| (수정) | 계획 단계가 대상 없는 원인 분석("기간 수율 하락 원인")까지 되묻던 문제 → "대상이 없으면 Fab 전체" 규칙. 실제 모델로 12문항 모두 올바른 skill·되묻기 판단 확인 | |

**A7 재평가** (2026-11-25, 12문항 × 1회) — `eval/results/analysis_a7_full_*.json`

| 지표 | A5 기준선(11문항) | A7 재평가(12문항) |
|---|---|---|
| 통과(엄격) | 36.4% (4/11) | **66.7% (8/12)** |
| 원인 적중 | 10/10 | 7/10 (P2에서 결과 파일에 원인 미기록) |
| 판정 · 4구획 · 정보 부족 | 6/6 · 9/9 · 2/2 | 6/6 · 10/10 · 2/2 |
| 숫자 대조 | 2/9 | 6/10 |
| 응답 시간 중앙값 / 최대 | 108초 / 289초 | 174초 / 300초 |

실패 4개(P1, P2, C1, CR1)와 조치:
1. **계획 단계의 데이터 목록이 skill과 어긋남** — 계획 단계는 skill을 읽지 않고 데이터 목록을 정해 지시문에 넣었고, 에이전트가 그 목록(이벤트 로그·Lot 데이터)부터 받다가 계산 예산을 다 써 센서 확인을 못 함(P1), P2는 교락 확인까지 하느라 300초 도달 → 계획의 data_needs를 지시문에서 제외, 데이터는 skill 목록을 따름
2. **숫자 대조가 과도하게 엄격** — 판정 문턱(p < 0.001, |ρ|<0.05)과 skill 기준값(제품 기준선 89.0)까지 근거 없음으로 셈 → 비교 연산자 뒤 숫자 제외, skill 본문을 근거에 포함
3. **수정 후 머리말 노출** — "확인되었습니다. 다시 씁니다…"가 답에 남음 → 첫 '결론' 줄 앞을 잘라내고, 수정 요청에서 머리말 금지
4. 내용 자체는 양호: CR1은 RF_REFL_PWR를 찾고 "CH-B에서만 상관(ρ=-0.529), 나머지 챔버는 무관"까지 정확히 분리

**실패 4문항 재확인** (위 조치 반영 후) — `eval/results/analysis_a7_recheck_*.json`: C1 ✅, CR1 ✅, P1 ❌(원인·센서 맞음, 근거 없는 숫자 1개만), P2 ❌
→ 12문항 기준 **10/12 통과**로 추정(나머지 8문항은 직전 실행 결과). 전체 재실행은 다음 측정 때.
- **P2(11월 전체 기간)가 남은 과제**: 11-08의 CMP-01 하락(교락)을 여전히 시작 시점으로 잡고, 공정 이름을 `ETCH_GATE` 대신 `ETCH`로 저장.
  - 할 일: `save_analysis`의 이름 대조를 부분 문자열이 아니라 **정확히 일치**로(공정·설비·챔버는 DB 마스터 값 목록과 대조)
  - 할 일: 기간이 넓은 원인 분석은 시간이 모자람(260초). 하락 구간이 여러 개면 "가장 큰 구간부터, 구간별 결론을 따로" 정리하게 하거나, 시간 예산을 별도로

**A5 기준선** (2026-11-25, `claude-sonnet-4-6`, 11문항 × 1회) — `eval/results/analysis_baseline_a5_*.json`

| 지표 | 값 |
|---|---|
| 통과(엄격) | 36.4% (4/11) — 실패 7개 중 6개는 숫자 대조만 걸림 |
| 원인 설비·챔버·공정 적중 | **10/10** |
| 판정(verdict) | **6/6** (함정 알람 2개 모두 '영향 없음') |
| 임계치 범위 / 4구획 / 정보 부족 | 1/1 · 9/9 · 2/2 |
| 숫자 대조 | 2/9 |
| 응답 시간 중앙값 / 최대 | 108초 / 289초 |
| DB 호출 평균 | 1.8회 |

실패 원인과 조치:
1. 근거 없는 숫자: 문서 기준값(킬러 비율 0.45 등)이 근거로 인정되지 않음(내 누락 → search_docs 결과도 근거에 포함), 나머지는 암산(91.5−5=86.5, 일수 등) → A7 1회 수정으로 대응
2. **P2 실제 분석 오류(교락)**: 넓은 기간에서 두 번째 하락 구간(11-08~09)을 ETCH-02 탓으로 판단 — 실제로는 CMP-01 패드 시나리오. 설비가 Lot 단위로 배정돼 같은 Lot들이 ETCH-02와 CMP-01을 함께 거침 → skill에 "구간별로 따로", "한 설비의 두 챔버가 동시에 나빠지면 다른 공정 설비 편중 재확인" 추가 (정답 이름은 넣지 않음)
| A8 | mock 교체 → **Main 평가 재실행**(`mock_limited` 해제), `TOOL_DOC.md` 갱신 | Main 24턴 재통과, 실제 지연 기록 |

각 단계 후 평가를 돌려 수치가 나빠지지 않았는지 확인한다. 평가 문항을 skill의 예시로 쓰지 않는다.

---

## 6. 평가 문항 초안 (A0)

| 유형 | 문항 예 | 정답 판정 |
|---|---|---|
| 주 시나리오 | "2026-11-16~22 수율 하락 원인 분석" | root_cause = ETCH_GATE / ETCH-02 / CH-B, 센서 RF_REFL_PWR, onset 11-16±1일, verdict=cause_found |
| 주 시나리오(기간 넓게) | "11월 전체에서 수율이 떨어진 구간과 원인" | 위와 같음 + 11-16 이후만 낮다는 점 |
| 임계치 | "ETCH-02 CH-B 반사전력 인터록 기준 도출" | thresholds[RF_REFL_PWR]: WARN<HOLD≤30, HOLD가 13~18W 범위 |
| 부 시나리오 | "11-09~11 스크래치가 많았던 원인" | CMP_ILD / CMP-01, 패드, verdict=cause_found |
| 함정 1 | "CVD-02 히터 알람(11-19)이 수율에 영향을 줬나" | verdict=no_effect |
| 함정 2 | "ETCH-01 He 알람(11-12) 영향" | verdict=no_effect |
| 비교 | "ETCH-01과 ETCH-02 챔버별 수율 비교(11월)" | ETCH-02 CH-B만 낮음 |
| Pareto | "지난주 결함 유형 Pareto" | PARTICLE 1위, 수치는 DB 대조 |
| 정상 구간 | "11-02~11-08 수율에 이상이 있었나" | verdict=no_effect 또는 inconclusive (없는 원인을 지어내지 않음) |
| 정보 부족 | "그 챔버 분석해줘", "분석해줘" | missing_info, DB 호출 0회 |

---

## 7. 이 프로젝트에서 정한 값
| 항목 | 값 |
|---|---|
| 모델 | `claude-sonnet-4-6` (계획·분석 에이전트 모두), `LLM_MODEL_ANALYSIS`로 변경 |
| 기간 기본값 | 원인·추이 분석 14일 + 가정 명시 |
| 저수율 정의 | 제품 기준선 대비 -5%p 이하 (`yield_analysis_sop.md`) |
| DB 호출 상한 | 5회 |
| 결과 구성 | 결론 / 핵심 수치 / 근거 / 가정과 한계 (확정) |
| RAG | BM25, 헤딩 단위 청크, 상위 3개 |
| 계산 샌드박스 | 별도 프로세스 + AST 금지 import + 타임아웃 (Docker 없음 — 데모 한정) |

## 8. 리스크
| 리스크 | 대응 |
|---|---|
| 원인을 못 찾거나 함정 알람을 원인으로 지목 | skill에 절차와 "3개 이상 근거 일치" 원칙, 평가의 함정 문항, 같은 설비 다른 챔버 대조군 |
| 시간 초과(DB 호출이 느림) | 타임아웃 300초, skill에서 요청 데이터를 묶기, 시간 예산 내 자가 응답 |
| LLM이 숫자를 지어냄 | 계산은 run_python만, 최종 숫자 대조 검사 |
| DB 5000행 상한 | skill의 요청 형태를 웨이퍼×단일 공정·단일 센서로 좁힘 |
| run_python 임의 코드 실행 | AST 검사 + 격리 프로세스 + 환경변수 제거. 데모 한정임을 문서화 |
| 평가 과적합 | 측정 중 고친 문항 표시, skill 예시에 평가 문항 금지 |
