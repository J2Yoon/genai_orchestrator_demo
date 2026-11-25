# 이어서 작업하기 (HANDOFF)

마지막 갱신: 2026-11-24. 이 파일만 읽어도 어디까지 했고 다음에 무엇을 할지 알 수 있게 쓴다.

## 1. 프로젝트 한 줄
반도체 불량 분석 멀티 에이전트 데모: Main(오케스트레이터) + DB + 분석 + 설비 코드 생성(C++).
참고 레포(`../orchestrator/repos/`)의 계층형 위임 구조를 따른다. 설계: `AGENT_DESIGN.md`, 전체 계획: `plan.md`.

## 2. 진행 상태

| 단계 | 상태 | 문서 |
|---|---|---|
| mock 데이터 (DB, RAG 문서·코드, 템플릿, 평가셋) | ✅ | `mock_data/README.md` |
| 1. 공통 기반 (`contracts/`, `mocks/`) | ✅ | `plan.md` |
| 1.5 웹 화면 (`web/`, :8000) | ✅ | `plan.md` |
| 2. DB agent (`agents/db_agent/`, :3701) | ✅ D0~D7 | `agents/db_agent/plan.md` |
| **3. Main agent (`agents/main_agent/`, :3700)** | **M0~M4 ✅ (평가 24턴 통과) / M5~M7 남음** | `agents/main_agent/plan.md` |
| **4. 분석 agent** | **A0~A7 ✅ + 차트(make_chart → 웹 SVG)**. 실제 agent가 :3702에서 동작(분석 mock 내림). 기준선: 원인 적중 10/10·판정 6/6, 엄격 통과 4/11(숫자 대조). 재평가 `analysis_a7_full_*` 실행 중 → 결과 확인 후 A8(Main 재평가) | `agents/analysis_agent/plan.md` |
| **5. 코드 생성 agent** | **G0~G3 ✅** — 고정 워크플로 조립 완료(가짜 LLM으로 전체 경로 통과). **다음은 G4(실제 LLM으로 띄워 기준 점수)** — codegen mock(:3703)을 내리고 `python -m agents.codegen_agent` 기동 | `agents/codegen_agent/plan.md` |
| 6. 통합 평가·스트리밍 | 미착수 | `plan.md` |

테스트: `.venv\Scripts\python -m pytest -q` → 208개 통과.

## 3. 바로 다음 할 일 — 분석 agent A0 (사용자 결정 2026-11-25: Main M5~M7보다 분석 agent 먼저)
분석 agent 계획은 `agents/analysis_agent/plan.md`. A0 = 평가셋(`eval/analysis_eval.yaml`)과 채점기부터.
계획에서 정한 것: skill 문서 5개(read_skill로 꺼내 읽음), 계산은 run_python(별도 프로세스), DB 호출 5회 상한,
분석 타임아웃 180→300초 상향 예정, AnalysisRecord에 verdict·onset·skill 필드 추가 예정.

### 미뤄둔 Main 마무리 (M5~M7)
M4 완료(2026-11-25): Main 실제 LLM 기준 점수 79.2% → 수정 후 24턴 모두 통과. 상세는 `agents/main_agent/plan.md`의 "M4 결과".
- M5 다중 턴 보강: 평가의 다중 턴 5개는 이미 통과. 되묻기 상한(2회) 시나리오와 평가 반복 측정(`--repeat 3`)으로 편차 확인이 남음
- M6 `postprocess.py`: 최종 답변 숫자 대조를 서버에서 로그로 남기기, 부분 실패 문구
- M7 `scripts/run_all.ps1`(한 번에 기동), 문서
- 분석·codegen mock은 **지시문 키워드**로 응답을 고른다(`mock_data/mock_responses/*.json`의 `match`). 매칭이 안 되면 mock을 넓힌다. 평가를 mock에 맞추지 않는다.
그다음 순서: 분석 agent → 코드 생성 agent → mock 교체 후 Main 재평가.

## 4. 확정된 결정
- LLM: Claude API. **모든 agent `claude-sonnet-4-6`** (GLM-5.2와 비슷한 수준으로 맞춤). `LLM_MODEL_{AGENT}`로 개별 변경.
  - DB agent D4~D7 수치는 `claude-haiku-5-5`로 측정(정확도 100%). Sonnet 4.6 재측정은 96%, 응답 p50 10.6초(약 1.8배 느림).
- 순서: DB → **Main** → 분석 → codegen (Main을 분석보다 먼저).
- 코드 생성 대상: C++17, GCC/Clang, CMake, GoogleTest. 실제 설비 통신 없음(`ISensorSource` + CSV).
- **git 사용 (2026-11-25부터)**: 원격 `https://github.com/J2Yoon/genai_orchestrator_demo.git`(비공개), 브랜치 `main`.
  커밋 작성자는 저장소 로컬 설정 `J2Yoon <J2Yoon@users.noreply.github.com>`. `.env`·`.venv`·`shared/`는 `.gitignore`로 제외. `fab.db`(8.7MB)는 바로 실행할 수 있게 함께 올린다(사용자 요청).
  push는 GitHub 브라우저 로그인이 필요하다(사용자가 직접). 한글 커밋 메시지는 파일로 넘긴다(`git commit -F 파일`).
- 화면은 CLI 대신 웹(`web/`)을 이미 만듦.
- 기간 없는 이력 조회 → 최근 7일 기본값 + `[가정]` 명시. "전체 기간"·"언제 ~했어?"는 기간 조건 없음.
- RAG: 별도 agent 없이 분석·codegen이 각자 검색 툴 보유.
- 기준일(오늘) 고정: 2026-11-24 (`FAB_TODAY`), 지난주 = 2026-11-16~22.

## 5. 실행 방법 (재부팅하면 서버는 모두 꺼져 있다)
```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_mocks.ps1
```
→ mock 3개(db·analysis·codegen)를 띄운다. DB는 실제 agent를 쓰므로 mock db를 끄고 실제를 띄운다:
```powershell
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match 'mocks.server db' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
```
```powershell
Start-Process .venv\Scripts\python.exe -ArgumentList '-m','agents.db_agent' -WindowStyle Hidden
```
```powershell
Start-Process .venv\Scripts\python.exe -ArgumentList '-m','agents.main_agent' -WindowStyle Hidden
```
```powershell
.venv\Scripts\python -m web.app
```
- 포트: main 3700 / db 3701 / analysis 3702 / codegen 3703 / web 8000
- `.env`에 `ANTHROPIC_API_KEY` 필요(이미 설정됨). 새 터미널에서 python/g++/cmake가 안 잡히면 터미널을 다시 연다.
- 한 번에 띄우는 `scripts/run_all.ps1`은 아직 없음(M7).

## 6. 평가 명령
```powershell
.venv\Scripts\python -m eval.run_db_eval --label <이름> [--repeat 3] [--only E01,M02]
```
```powershell
.venv\Scripts\python -m eval.run_main_eval --label <이름> [--only S1,D01]
```
결과는 `eval/results/`. DB 30문항 1회에 Sonnet 4.6으로 약 6~9분.

## 7. 버그·오답 기록
`docs/bug_log.md` — 개발 중 찾은 버그와 평가 오답(26건, 분류·원인·수정·재발 방지 테스트).
**버그를 찾으면 고치는 커밋과 함께 여기에 추가한다.** 미해결: B21(분석 P2 교락 오판).

## 8. 알아둘 함정
- Windows PowerShell 5.1: 한글이 든 `.ps1`은 UTF-8 BOM이어야 한다. `Invoke-RestMethod`로 한글 응답을 보면 깨져 보이지만 서버 응답은 정상.
- 코드를 고친 뒤에는 해당 agent 프로세스를 재시작해야 반영된다.
- MinGW에서 ASan/UBSan이 안 될 수 있음 → 템플릿의 `FAB_SANITIZE=OFF`.
- 코드 생성 빌드는 `%TEMP%\fab_codegen`(ASCII 경로)에서 한다. GoogleTest 캐시도 거기 있어서 임시 폴더를 지우면 사라진다 →
  `.venv\Scripts\python -m agents.codegen_agent.setup_deps` 를 다시 실행(약 30초, 인터넷 필요).
- 평가셋을 측정 중에 고친 문항: DB의 H02(문항 모호), M08(기본값 정책). 같은 문항으로 계속 다듬으면 과적합 → 새 문항 추가 필요.
- 정답 파일 `mock_data/eval/ground_truth.json`은 에이전트 코드·프롬프트에서 읽지 않는다(평가 전용).
- 미구현으로 보류: Main의 대화 길이 자르기(최근 20턴), 진행 스트리밍(SSE), 프롬프트 캐싱.
