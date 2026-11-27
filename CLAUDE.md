# CLAUDE.md — Fab AI 어시스턴트 (반도체 수율 분석 멀티 에이전트 데모)

## 무엇인가
자연어 질문 한 줄 → 원인 설비·챔버 분석, 근거 문서, FDC 인터록 기준값, C++ 인터록 코드 초안.
Main(오케스트레이터, :3700)이 DB(:3701) · 분석(:3702) · 코드 생성(:3703) agent에 일을 나눈다. 웹 화면은 :8000.
설계 `AGENT_DESIGN.md`, 진행 상황 `HANDOFF.md`(작업 시작 전에 먼저 읽기), 전체 계획 `plan.md`.

## 폴더
- `agents/<name>_agent/` — agent별 코드 · `plan.md` · `TOOL_DOC.md`. 분석 절차 문서는 `agents/analysis_agent/skills/*.md`
- `rag/index.py` — 문서 검색(BM25, md·pdf·txt). 문서는 `mock_data/rag_docs/`
- `contracts/` 공통 스키마·설정 · `mocks/` agent mock · `web/` 화면 · `eval/` 평가셋과 채점기 · `tests/` pytest
- `mock_data/` 가상 Fab 데이터(csv → SQLite `fab.db`), 코드 템플릿

## 명령
```powershell
.venv\Scripts\python -m pytest -q                        # 전체 테스트 (먼저 돌리고, 끝나고 다시 돌린다)
powershell -ExecutionPolicy Bypass -File scripts\run_mocks.ps1   # mock 서버
.venv\Scripts\python -m agents.<db|analysis|codegen|main>_agent  # 실제 agent 기동
.venv\Scripts\python -m eval.run_main_eval                # 평가 (LLM 호출 = 비용, 사용자에게 먼저 묻기)```
- Windows 콘솔은 cp949 — 한글 출력은 파일(UTF-8)로 쓰고 읽는다. 시스템 `python` 말고 `.venv\Scripts\python` 사용.

## 규칙
- 사용자는 한국어로, 짧게 승인한다. 단계마다 계획(plan.md) 먼저 쓰고 승인 후 구현.
- 기준일은 `FAB_TODAY`=2026-11-24 고정(지난주 = 11-16~22). 수율은 die 합계(SOP), `yield_pct` 단순 평균 금지.
- 버그·평가 오답을 고치면 `docs/bug_log.md` 에 B번호로 남기고 커밋 메시지에 번호를 적는다.
- 평가를 mock에 맞춰 고치지 않는다. 테스트가 깨지면 원인을 먼저 본다.
- 기능을 추가·변경하면 `apply_guide/`(회사 프로젝트로 옮기는 가이드)에 반영할 것이 있는지 보고 같이 고친다 — 의존 관계(02의 4-3), 항목별 주의점(03의 3번), 데모 전용 목록(01), 통신 계약(04), 데이터만 바꿔 새로 만드는 절차(05).
- RAG 문서 추가·개정은 `.claude/skills/rag-doc-add/SKILL.md` 를 따른다.

## 보안 · git
- `.env`(API 키) · `.venv` · `shared/` 는 커밋 금지. 커밋 전 스테이징 파일에 `sk-ant-` 가 없는지 확인.
- `git add -A` 금지 — 바꾼 파일만 경로로 올린다. 모르는 새 파일은 사용자에게 묻는다.
- push는 사용자 승인 후. 한글 커밋 메시지는 파일로(`git commit -F`).
- 데이터 · 이름 · 설비 번호는 모두 가상이다. 실제 회사 정보를 넣지 않는다.
