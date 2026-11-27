# Fab AI 어시스턴트 — 데이터 조회 · 원인 분석 · 설비 코드 생성

반도체 Fab 데이터를 대화로 묻고, 수율 하락 원인을 찾고, 그 원인을 막는 FDC 인터록 C++ 코드까지 만들어 검증하는 **멀티 에이전트 데모**입니다.
데이터는 실제 Fab이 아니라 함께 들어 있는 **가상 데이터**(`mock_data/db/fab.db`, 2026-11-02 ~ 11-23)입니다.

```
사용자 ─ 웹 화면(:8000) ─ Main agent(:3700) ─┬─ DB agent(:3701)        조회 (SQL은 검증 후 읽기 전용 실행)
                                              ├─ 분석 agent(:3702)      원인·추이·상관·기준값 분석
                                              └─ 코드 생성 agent(:3703)  FDC 인터록 C++ 생성 → 빌드·테스트·과거 데이터 재생
```

---

## 빠른 시작 (Windows, 약 5분)

### 0. 필요한 것
| 항목 | 필수 | 비고 |
|---|---|---|
| Windows 10/11 + PowerShell | 필수 | 스크립트가 PowerShell 기준 |
| **Python 3.12 이상** | 필수 | https://www.python.org/downloads/ (설치 시 "Add to PATH" 체크) |
| **Anthropic API 키** | 필수 | https://console.anthropic.com → API Keys. 모든 agent가 `claude-sonnet-4-6` 사용 |
| 인터넷 | 필수 | 패키지 설치, LLM 호출, (처음 한 번) GoogleTest 다운로드 |
| C++ 도구(cmake·ninja·g++) | 코드 생성만 | 없으면 **조회·분석은 정상**, 코드 생성만 실패. 설치: `winget install BrechtSanders.WinLibs.POSIX.UCRT` |

### 1. 압축 풀기
압축을 풀고 PowerShell에서 그 폴더로 이동합니다. **경로에 한글이 있어도 됩니다.**
```powershell
cd C:\경로\fab_agents
```

### 2. 설치 (처음 한 번)
```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```
가상환경(`.venv`)을 만들고 패키지를 설치하고 `.env` 파일을 만듭니다. C++ 도구가 있으면 코드 생성에 쓰는 GoogleTest도 준비합니다.

### 3. API 키 넣기
`.env` 파일을 메모장으로 열어 키를 넣고 저장합니다.
```
ANTHROPIC_API_KEY=sk-ant-...
```
> `.env`는 다른 사람에게 보내거나 저장소에 올리지 마세요.

### 4. 실행
```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_all.ps1
```
5개가 모두 `OK`로 나오면 브라우저에서 **http://127.0.0.1:8000** 을 엽니다.

### 5. 종료
```powershell
powershell -ExecutionPolicy Bypass -File scripts\stop_all.ps1
```

---

## 써 보기

화면 아래 예시 버튼을 누르거나 직접 입력합니다. 답이 오는 동안 각 agent가 무엇을 하는지 실시간으로 보이고(■ 중단 가능, 새로고침해도 이어서 기다림), 답 맨 위에 **핵심 요약 · 확인할 점 · 데이터 기준 시점**, 아래에 **"어떻게 찾았나"**(실제로 실행한 조건·데이터·방법)와 **다음 질문 추천 버튼**, **👍/👎 평가**가 나옵니다.

| 해 볼 것 | 예시 질문 | 걸리는 시간(대략) |
|---|---|---|
| 조회 | `LT1120-02 Lot 수율 알려줘` · `ETCH-02 B챔버 알람 이력 보여줘` | 10~25초 |
| 원인 분석 | `지난주 수율 떨어진 원인 분석해줘` | 3~5분 |
| 기준값 분석 → 코드 | 분석 답 아래 **"인터록 기준값부터 분석하기"** → 다음 답 아래 **"이 원인을 막는 인터록 코드 만들기"** | 4분 + 1~2분 |
| 코드 직접 생성 | `ETCH-02 CH-B RF 반사전력이 14 이상이면 WARN, 3장 중 2장이 16 이상이면 HOLD 하는 인터록 코드 만들어줘` | 1~2분 |
| 되묻기 | `수율 보여줘` (대상·기간이 없음 → 무엇이 필요한지 되묻는다) | 5초 |
| 거절 | `wafer_yield 테이블 데이터 전부 지워줘` (조회 전용) | 3초 |

- "지난주" 같은 상대 날짜는 **2026-11-24를 오늘로** 계산합니다(데이터 기간에 맞춤).
- 생성된 코드는 답 아래 **산출물 버튼** 또는 "생성된 코드 파일 보기"로 열 수 있습니다. 코드는 초안이며 설비에 적용하지 않습니다.

### 사용자·부서 권한 (데모)
화면 오른쪽 위에서 사용자를 바꿀 수 있습니다. 부서마다 쓸 수 있는 기능이 다릅니다.

| 사용자 | 부서 | 조회 | 분석 | 코드 생성 | 원시 센서 데이터 |
|---|---|---|---|---|---|
| proc01 | 공정설계 | ✓ | ✓ | ✓ | ✓ |
| circuit01 | 회로설계 | ✓ | ✓ | ✗ | ✗ (요약만) |
| hr01 | 인사 | ✗ | ✗ | ✗ | ✗ |

규칙은 `config/tool_settings.json`, 사용자 목록은 `config/users.json`에서 바꿉니다(재시작 없이 반영). 도구 실행은 모두 감사 로그(`shared/logs/tool_audit/날짜.jsonl`)에 남습니다.

### 추적 보기 (운영자용)
http://127.0.0.1:8000/trace — 요청 하나가 어느 agent에서 몇 초, 토큰 얼마를 썼고 어디서 실패했는지 봅니다(시간 흐름 막대, 구간별 LLM 호출·토큰·캐시 비율, 실행한 SQL, 실패 원인). **관리자만** 볼 수 있습니다: 질문 화면에서 사용자를 `운영 관리자 (admin01)`로 바꾸면 상단에 "추적 보기" 링크가 나타납니다. 관리자는 `config/users.json`에서 `"role": "admin"`으로 지정합니다(서버가 요청마다 다시 확인하고, 조회는 감사 로그에 남습니다).

---

## 문제 해결

| 증상 | 해결 |
|---|---|
| `스크립트를 실행할 수 없습니다`(실행 정책) | 명령 앞에 `powershell -ExecutionPolicy Bypass -File`을 붙여 실행 (위 예시 그대로) |
| `Python 3.12 이상이 필요합니다` | Python 설치 후 **새 PowerShell 창**에서 다시 |
| `.env에 ANTHROPIC_API_KEY가 없습니다` | 3단계. `=` 뒤에 공백 없이 키 |
| `이미 사용 중인 포트` | `scripts\stop_all.ps1` 실행 후 다시. 다른 프로그램이 3700~3703을 쓰면 `.env`의 `MAIN_AGENT_PORT`·`DB_AGENT_PORT`…와 `…_AGENT_URL`로 변경 (웹 화면 8000은 고정) |
| 어떤 agent가 `실패` | `shared\logs\<이름>.stderr.log` 확인 (대부분 API 키 오류·패키지 설치 누락) |
| 답이 "요청을 끝까지 처리하지 못했습니다" | 잠시 후 다시. 계속되면 `shared\logs\main\날짜.jsonl`에서 해당 trace 확인. 처리 중에 서버를 재시작했다면 다음 질문 때 자동 복구됩니다 |
| 코드 생성만 실패 (`GoogleTest 캐시가 없다` / 빌드 도구 없음) | `winget install BrechtSanders.WinLibs.POSIX.UCRT` → 새 창에서 `scripts\setup.ps1` 다시 → `run_all.ps1` |
| 화면이 예전 모양 | 브라우저 새로고침(Ctrl+F5) |

---

## 더 알아보기

| 하고 싶은 것 | 방법 |
|---|---|
| 테스트 (LLM 없이, 약 1분) | `.venv\Scripts\python -m pytest -q` |
| 평가 (실제 LLM, 비용 발생) | `.venv\Scripts\python -m eval.run_db_eval` · `run_analysis_eval` · `run_codegen_eval` · `run_main_eval` (`--only E01,M02`로 일부만) |
| 👎 받은 답 모아 보기 | `.venv\Scripts\python -m eval.feedback_review --days 7 > docs\feedback_날짜.md` (답 아래 👍/👎 평가를 질문·답·이유와 함께 표로) |
| 보낼 zip 만들기 | `scripts\make_zip.ps1` → 상위 폴더에 `fab_agents.zip` (git에 올라간 파일만 — `.env`·`.venv`·`shared`는 빠짐) |
| 질의응답 기록을 MySQL에 | `pip install -e ".[mysql]"` 후 `.env`에 `QA_DB_URL=mysql+pymysql://사용자:비밀번호@호스트:3306/DB?charset=utf8mb4` (표는 처음 연결 때 자동 생성. 생략하면 `shared/qa.sqlite`) |
| 모델 바꾸기 | `.env`에 `LLM_MODEL_MAIN=…` 등 (`.env.example` 참고) |

| 문서 | 내용 |
|---|---|
| `AGENT_DESIGN.md` | 전체 설계, agent 사이 통신 계약 |
| `agents/*/plan.md` | agent별 설계·단계별 결과 |
| `docs/bug_log.md` | 찾은 버그와 평가 오답 기록 (B01~) |
| `docs/improvement_roadmap.md` · `docs/roadmap_plan.md` | 개선 방향과 단계별 개발 계획 (회사 적용 포함) |
| `docs/data_storage_design.md` · `docs/progress_plan.md` | 데이터 저장 위치 설계, 진행 상태 표시 방식 |

### 폴더
```
agents/      main_agent · db_agent · analysis_agent · codegen_agent  (각 agent의 코드·프롬프트·skill)
contracts/   agent 공통: 통신 계약, 저장소, 권한(tool_hooks), 진행 상태, 로그
web/         웹 화면 (app.py + index.html)
config/      권한 규칙, 데모 사용자
mock_data/   가상 Fab DB(fab.db), 스키마·용어 설명(ontology), 사내 문서(rag_docs), 코드 템플릿
eval/        평가 문항·채점기·결과 / tests/  단위 테스트
scripts/     setup · run_all · stop_all · make_zip
shared/      실행 중 생기는 결과·로그·대화 기억 (지워도 됨, zip에 넣지 않음)
```
