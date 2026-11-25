# 개발 계획 (plan.md)

설계: [`AGENT_DESIGN.md`](AGENT_DESIGN.md) / 데이터: [`mock_data/`](mock_data/README.md)
목표: **데모가 끝까지 도는 것**. "지난주 수율 하락 원인 찾아서 그거 막는 인터록 C++로 만들어줘" 한 문장으로
Main → 분석 → DB → 분석 → Main → codegen → DB → codegen(빌드·테스트·재생) → Main 응답까지 동작.

---

## 0. 환경 전제 (현재 PC 기준)

| 항목 | 상태 | 계획에 주는 영향 |
|---|---|---|
| Python 3.12, GCC 16.2, CMake 4.4 | 설치됨 | 그대로 사용 |
| Docker | **없음** | 원본처럼 compose 대신 **로컬 프로세스 4개**(런처 스크립트). codegen 샌드박스는 임시 폴더 + subprocess 타임아웃으로 대체 |
| git | **사용 안 함 (확정)** | 버전 관리 없이 진행. 단계 완료 시점마다 폴더 백업 권장 |
| LLM | **확정: Claude API** | `langchain-anthropic`의 `ChatAnthropic`. 키는 `.env`의 `ANTHROPIC_API_KEY`(커밋 금지). 모델 기본값: **모든 agent `claude-sonnet-4-6`** (결정 2026-11-24, GLM-5.2와 비슷한 수준으로 맞춤) — `LLM_MODEL_{AGENT}` 환경변수로 agent별 변경 가능 |

## 1. 기본 결정 (원본 레포 방식을 데모 규모로 축소)

| 항목 | 원본 | 이 프로젝트 | 이유 |
|---|---|---|---|
| 레포 | 에이전트별 레포 | **모노레포 1개, 에이전트별 패키지** | 1인/소규모 데모. 경계는 패키지로 유지 |
| 통신 | HTTP `/v1/invoke` | 동일 (FastAPI) | 설계 그대로, 나중에 분리 쉬움 |
| 에이전트 프레임워크 | LangChain `create_agent` | 동일 | 원본과 같은 패턴 |
| 결과 저장소 | 공유 폴더 Parquet | 동일 (`./shared/`) | |
| 진행 스트리밍 | SSE (방식 B) | **6단계로 미룸** | 데모 필수 아님 |
| 배포 | compose/systemd | `scripts/run_all.ps1` | Docker 없음 |

## 2. 폴더 구조

```
final_project/
├─ AGENT_DESIGN.md, plan.md
├─ mock_data/                     # 완료
├─ pyproject.toml                 # 공통 의존성, 패키지 4개 + contracts
├─ .env.example                   # ANTHROPIC_API_KEY, *_AGENT_URL, SHARED_DIR, FAB_DB_PATH, LLM_MODEL
├─ contracts/                     # = 원본 agent-contracts
│  ├─ schemas.py                  # AgentRequest/Response v1.1, Artifact, ProgressEvent
│  ├─ analysis_schema.py          # analysis_id JSON 스키마 (분석↔codegen 계약)
│  ├─ store.py                    # result/analysis/artifact 저장·읽기 (경로 규칙, 원자적 쓰기, TTL 정리)
│  ├─ client.py                   # call_agent(url, task, refs) — trace_id/depth 전파, 오류→문자열
│  └─ server.py                   # make_app(agent_fn): /v1/invoke, /health, depth 검사, 로깅
├─ agents/
│  ├─ db_agent/       (:3701)     # tools: list_tables, describe, probe_values, run_sql(SELECT만), 템플릿 쿼리
│  ├─ analysis_agent/ (:3702)     # tools: call_db, load_result, run_python(pandas), search_docs, save_analysis
│  ├─ codegen_agent/  (:3703)     # 고정 워크플로: 파싱→DB→analysis 로드→RAG→생성→검증 루프→재생
│  └─ main_agent/     (:3700)     # tools: call_db/analysis/codegen, checkpointer, 간단 웹 UI 또는 CLI
├─ rag/                           # 공용 검색 모듈 (분석·codegen이 import)
├─ mocks/                         # mock_responses/*.json을 서빙하는 mock 서버 (포트 동일)
├─ shared/                        # 런타임 산출물 (gitignore)
├─ eval/run_eval.py               # eval_questions.yaml 채점
├─ scripts/run_all.ps1, run_mocks.ps1
└─ tests/
```

## 3. 단계별 계획

각 단계는 **완료 기준(DoD)** 을 통과해야 다음으로 넘어간다. 괄호는 예상 소요.

### 1단계 — 공통 기반 (0.5일) ✅ 완료 (2026-11-24, 테스트 17개 통과)
- `contracts/`: 스키마 v1.1, store, client, server 팩토리
- `mocks/`: mock_responses JSON을 키워드 매칭으로 돌려주는 서버 4개
- 로깅: JSON 한 줄, `trace_id/depth/agent/elapsed/status`
- **DoD**: 계약 테스트(pydantic 왕복, depth>2 거부), mock 4개 `/health` OK, `call_agent`로 mock 호출 성공

### 1.5단계 — 웹 화면 ✅ 완료
- `web/app.py`(:8000) + `web/index.html`: 채팅, 에이전트 상태, 호출 흐름, 산출물 뷰어
- Main이 없으면 키워드 기반 **개발용 라우터**로 서브 agent 직접 호출. 5단계에서 Main에 `POST /chat {message, session_id}` → `{trace_id, answer, steps, artifacts}`를 구현하면 자동 전환
- 실행: `scripts\run_mocks.ps1` 후 `.venv\Scripts\python -m web.app` → http://127.0.0.1:8000

### 2단계 — DB agent (1일) ✅ 완료 (평가 30문항×3 정확도 100%) → 상세: [`agents/db_agent/plan.md`](agents/db_agent/plan.md)
- SQLite read-only 연결(`file:...?mode=ro`), `sqlglot`으로 SELECT 단일문만 허용, 테이블 화이트리스트, 강제 LIMIT, 타임아웃(`progress_handler`)
- `fab_ontology.yaml`을 실행 시 읽어 시스템 입력으로 주입
- 50행 초과 → Parquet 저장 + `result_id` + 요약 + 샘플 3행
- 정보 부족 → `error_kind=missing_info` + `missing` + 후보(probe)
- **DoD**: 평가 A01~A05 통과, 쓰기 SQL/DROP 시도 차단 테스트, 큰 결과 Parquet 파일 생성 확인

> **순서 변경 (2026-11-24)**: DB 다음에 **Main을 먼저** 만든다 → 진행 순서는 DB ✅ → **Main** → 분석 → codegen → 통합 평가.
> Main은 분석·codegen mock(:3702, :3703)을 상대로 개발하고, 두 agent가 완성되면 mock만 교체해 재평가한다. 아래 절은 문서상 위치만 예전 순서이고, 단계 번호가 실제 순서다.

### 4단계 — 분석 agent (1.5일, **다음 작업**) → 상세: [`agents/analysis_agent/plan.md`](agents/analysis_agent/plan.md)
- `call_db` 툴(depth+1, 요청당 5회 상한), `load_result`, `run_python`(pandas, 제한된 실행 — 별도 프로세스 + 타임아웃)
- RAG `search_docs`: 데모 규모라 **BM25(rank_bm25) + 문서 헤딩 단위 청크**로 시작. 임베딩은 필요할 때 교체
- 분석 skill 프롬프트 3개 우선: ① 공통성 분석 ② 챔버/센서 비교·임계치 도출 ③ 결함 Pareto·Wafer Map 패턴
- 반환: 결론/핵심 수치/근거/가정과 한계 + `analysis_id` 저장(스키마 검증)
- **DoD**: B01(원인 ETCH-02/CH-B 적중), B02, B04(함정 회피) 통과. mock DB가 아니라 실제 DB agent로

### 5단계 — codegen agent (2일, **다음 작업**) → 상세: [`agents/codegen_agent/plan.md`](agents/codegen_agent/plan.md)
- 고정 워크플로(LangGraph 또는 순수 Python 함수 체인). LLM은 "템플릿 빈칸 채우기"와 "오류 수정" 두 곳만
- `sensors.generated.hpp`는 **코드가** DB 센서 메타로 생성
- 검증 파이프라인: 금지 패턴(정규식) → 센서 대조 → `cmake + g++ -Werror` 빌드 → `cppcheck` → gtest → 재생(replay)
  - MinGW에서 ASan 미지원 시 `FAB_SANITIZE=OFF`
  - GoogleTest는 첫 빌드 때 FetchContent로 받고, 이후 캐시 폴더(`shared/.deps`) 재사용
- 수정 루프 최대 3회, 실패 시 마지막 오류와 함께 `error`
- 산출물 `shared/artifacts/{날짜}/{artifact_id}/` (코드 + test_report.json)
- **DoD**: C01, mock `tr-demo-a1.json`을 입력으로 D01 후반부(코드 생성) 통과. 재생 결과 오차단 0.5% 이하

### 3단계 — Main agent (1일) ✅ M0~M4 완료 (M5~M7 마무리는 분석 agent 뒤로) → 상세: [`agents/main_agent/plan.md`](agents/main_agent/plan.md)
- 라우팅 툴 3개 + docstring(각 agent 쪽이 작성 — 원본 4장 원칙)
- checkpointer(`InMemorySaver`), 대화 속 `analysis_id/artifact_id` 기억 → D02 처리
- 되묻기 상한 2회, `missing_info`는 사용자 질문으로 변환
- 인터페이스: 우선 **CLI 대화**, 여유 있으면 간단 웹(FastAPI + 정적 HTML)
- `scripts/run_all.ps1`: db → analysis → codegen → main 순 기동, `/health` 대기
- **DoD**: D01 한 문장 데모 end-to-end 성공, X01/X02 정상 처리

### 6단계 — 평가·마무리 (1일)
- `eval/run_eval.py`: 17문항 실행 → 라우팅 정확도, 원인 적중, 센서명 환각 0건, 빌드 통과율 리포트
- 진행 스트리밍(SSE) — 시간 남으면
- README: 실행 방법, 데모 시나리오 대본

## 4. 개발 순서의 원칙
- 순서: DB → **main** → 분석 → codegen (2026-11-24 변경). 아직 없는 agent는 mock으로 대신하고, 완성되면 교체 후 재평가
- 각 agent는 단독 실행 + 단독 테스트 가능해야 함 (`python -m agents.db_agent`)
- 안전장치는 프롬프트가 아니라 코드로 (원본 원칙)
- 정답 파일(`ground_truth.json`)은 에이전트 코드·프롬프트에서 절대 읽지 않음 (평가에서만)

## 5. 리스크와 대응

| 리스크 | 대응 |
|---|---|
| Sonnet 4.6은 Haiku 5.5보다 느리고 비쌈 (DB agent 응답 6초 → 16~21초, 입력 $3/출력 $15 per 1M) | 중첩 호출(main→분석→db) 시간 예산을 평가로 확인. 지식 yaml 프롬프트 캐싱 우선 검토. 필요하면 DB 구조화 단계만 빠른 모델로 |
| Windows에서 C++ 샌드박스 부재 | 임시 폴더 격리 + 금지 패턴 선검사 + subprocess 타임아웃. 데모 한정임을 문서화 |
| GoogleTest 다운로드 실패(오프라인) | 첫 실행 시 미리 받아 `shared/.deps`에 캐시 |
| 분석 agent가 원인을 못 찾음 | skill 프롬프트에 SOP(공통성 → 센서 → 결함 → 이벤트) 절차 명시, `chamber_yield` 템플릿 쿼리 제공 |
| main 300s 초과 (D 패턴) | 데모는 600s로 설정(설계 10장 미결정 항목 → 여기서 600s로 결정) |

## 6. 시작 전 확인할 것
1. ~~LLM~~: Claude API로 확정. API 키는 사용자가 `.env`에 직접 입력
2. ~~git~~: 사용 안 함
3. ~~인터페이스~~: CLI로 시작
