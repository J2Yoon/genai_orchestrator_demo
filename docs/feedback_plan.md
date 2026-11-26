# T2. 답변 평가(👍/👎) — 개발 계획

> 지금은 답이 틀리거나 쓸모없어도 우리가 알 방법이 사용자 말뿐이다. 평가셋(eval)은 우리가 만든 질문만 본다.
> 답마다 👍/👎를 받아 **실제 사용에서 틀린 답을 모으고**, 버그 기록(`docs/bug_log.md`)·평가셋의 후보로 쓴다.

## 1. 사용자가 보는 것
```
(답 본문 · 어떻게 찾았나 · 추천 버튼)
이 답이 도움이 됐나요?  👍  👎
```
- 👍 → 바로 저장, "고맙습니다" 표시.
- 👎 → 이유 고르기(여러 개) + 한 줄 의견(선택) → 보내기
  - 이유: **숫자·사실이 틀림 / 질문과 다른 답 / 근거가 부족함 / 너무 느림 / 기타**
- 다시 누르면 바꿀 수 있다(마지막 것만 유효). 새로고침해도 이미 누른 건 표시.
- 취소된 답·"처리 중" 안내·접수 실패 같은 시스템 문구에는 버튼을 안 단다.

## 2. 저장 — 로그로 (LLM 없음, 동작에 영향 없음)
- `POST /api/feedback` `{trace_id, user_id, rating: up|down, reasons: [], comment}` (웹)
  - **본인 답에만** — 요청 owner(취소·결과 조회와 같은 확인)와 user_id가 같아야 저장. 다르면 403
  - rating·reasons는 정해진 값만, comment는 300자까지
- 저장 위치: 일별 로그 `shared/logs/feedback/<날짜>.jsonl` (기존 `log_utils` 형식 — 진행·감사 로그와 같은 원칙, R4 이후엔 로그 저장소로)
  - 한 줄: `{ts, trace_id, user_id, dept, rating, reasons, comment}` — 질문·답 원문은 넣지 않는다. 필요하면 trace로 Main 요약 로그와 이어 본다
- 화면이 이미 누른 값을 다시 보이게: `/api/result/{trace}` 응답과 동기 응답에 `feedback` 필드(그 trace의 마지막 평가)

## 3. 활용 — 👎 모아 보기
- `eval/feedback_review.py` (새): 기간(기본 최근 7일)의 👎를 trace별로 모아 **질문 · 답 앞부분 · 거친 agent · 이유 · 의견**을 md 표로 출력 (Main 요약 로그와 trace로 연결). 👍/👎 비율도 agent 경로별로.
  - 사용: `.venv\Scripts\python -m eval.feedback_review --days 7 > docs/feedback_YYYYMMDD.md`
  - 여기서 고를 만한 건 버그 기록(B번호)이나 평가셋 문항 후보로 — **사람이 판단**(자동으로 평가셋에 넣지 않음. CLAUDE.md "평가를 mock에 맞춰 고치지 않는다"와 같은 원칙)
- 진행 상태·감사 로그처럼 보관 기간 정리 대상.

## 4. 바꾸는 파일
- `web/app.py` (`/api/feedback`, result 응답에 feedback), `web/index.html` (버튼·이유 고르기·표시)
- `contracts/feedback.py` (새) — 저장·검증·trace별 마지막 평가 읽기 (`log_utils` 사용)
- `eval/feedback_review.py` (새)
- 테스트 `tests/test_feedback.py`
- `README.md` "더 알아보기"에 👎 모아 보기 명령, `apply_guide/03` 주의점

## 5. 테스트
- 저장: 정상 / 본인 아니면 403 / 없는 trace 404 / 이상한 rating·이유 거부 / comment 300자 자르기 / 다시 누르면 마지막 값
- result 응답에 마지막 평가가 실림
- review: 가짜 로그(요약 2건, 👎 1건·👍 1건)로 md에 👎만 질문·이유와 함께 나옴, 비율 계산
- 브라우저: 조회 1건(비용 작음) → 👍 → 👎로 바꾸고 이유·의견 → 새로고침해도 표시 유지 → review 출력에 나옴

## 6. 위험
- 의견 칸에 민감한 내용을 적을 수 있다 → 로그와 같은 보관 기간·접근 범위, 화면에 "개인정보는 적지 마세요" 안내
- 👎가 많아도 원인 분류는 사람이 해야 한다 — 이유 선택지로 1차 분류만

## 7. 크기
반나절~1일

## 8. 결과 (2026-11-26)
- 구현: `contracts/feedback.py`(검증·owner 확인·일별 로그·trace별 마지막 값), 웹 `/api/feedback/{trace}`·`/api/feedback/reasons`·결과 응답의 `feedback`, 화면 평가 막대(👎 → 이유 5개 + 한 줄 의견), `eval/feedback_review.py`
- 테스트 `tests/test_feedback.py` 5개, 전체 485 통과
- 브라우저(실제 LLM 조회 1건): 👍 → "고맙습니다", 👎로 바꿔 '숫자·사실이 틀림' + 의견 → 저장, 버튼 표시 갱신. `feedback_review --days 1` 출력에 질문·답 앞부분·경로(db)·이유·의견이 나옴
- 계획과 다른 점: "새로고침해도 이미 누른 값 표시"는 **새로고침으로 이어받은 답**에만 해당 — 화면이 지난 대화 기록을 다시 그리지 않으므로(대화 목록은 U8). 결과 응답에 `feedback`을 실어 두어 U8에서 그대로 쓸 수 있다
- 브라우저 확인 때 남긴 👎 1건은 로컬 로그(`shared/`, 커밋 안 됨)에만 있다
- **이후 변경 (T3)**: 저장을 로그 → 질의응답 기록과 같은 DB(`qa_feedback` 표, 덮어쓰기)로 옮겼다. 로그 보관 기간(14일)에 지워지는 문제와 질문과 이어 보기 번거로운 문제 때문 (`docs/qa_store_plan.md`)
