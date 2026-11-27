# 피드백을 평가셋으로 되돌리기 plan (2026-11-27)

## 0. 목적
👎 받은 질문이 평가 문항이 되는 길을 만든다. 지금은 평가(T2)와 질의응답 기록(T3)이 쌓이고 `eval/feedback_review.py`가 👎 목록을 md로 보여 주지만,
거기서 평가 문항으로 옮기는 일은 전부 손으로 해야 한다 → 실제로는 안 하게 된다.
회사 데이터로 가면 평가셋을 키우는 가장 현실적인 재료가 사용자의 👎이다.

## 1. 지키는 것 (앞서 정한 결정)
- **자동으로 평가셋에 넣지 않는다.** 정답은 사람이 SQL로 구해 적는다(agent가 낸 답을 정답으로 삼지 않는다). 이 도구는 **초안**만 만든다
- **`qa_triage` 테이블은 만들지 않는다**(사용자 결정 — 개선 사항으로만). 새 테이블 없이 기존 `qa_turn`·`qa_feedback`만 읽는다
- 처리 여부는 파일로 구분한다: 이미 초안이나 평가셋에 들어간 요청 번호는 다시 만들지 않는다

## 2. 흐름
```
화면 👎 → qa_feedback (이미 있음)
   │
   ▼  python -m eval.feedback_to_eval --days 7
shared/eval_candidates/feedback_YYYYMMDD.yaml   ← 초안 (평가셋과 같은 형식, needs_review: true)
   │
   ▼  사람: 질문이 평가할 만한가? 기대 경로·정답을 채우고 needs_review를 지운다
   ▼  python -m eval.run_main_eval --file <초안>     ← 채운 문항만 돌려 본다
   ▼  사람: eval/main_eval.yaml 에 옮긴다 (source.trace_id는 남긴다 — 중복 방지·출처)
```

## 3. 초안 형식 (`eval/main_eval.yaml`과 같음 + 출처)
```yaml
- id: FB-1a2b3c4d                 # 요청 번호에서
  needs_review: true              # 사람이 채우기 전에는 러너가 건너뛴다
  source: {trace_id: tr-…, rated_at: "2026-11-27 15:30", dept: 공정설계, reasons: [숫자가 틀림], comment: "…"}
  turns:
    - user: "지난주 게이트 식각 설비·챔버별 수율 보여줘"     # 같은 대화의 앞 턴 — 맥락용, 채점 항목 없음
    - user: "그중 제일 낮은 챔버는?"                        # 👎 받은 턴
      observed_route: [db]          # 그때 실제로 간 경로 (맞는지 사람이 판단)
      observed_answer: "…앞 300자"  # 그때의 답 (정답 아님)
      # route: []                   # ← 사람이 채운다
      # answer_contains: []         # ← 사람이 SQL로 구한 정답
```
- 👎 받은 턴이 후속 질문이면 앞 턴 없이 재현되지 않는다 → 같은 세션의 앞 턴(성공한 것, 최대 3개)을 맥락으로 넣는다
- `observed_*`는 채점기가 읽지 않는 이름으로 둔다 — 관찰값이 실수로 정답 노릇을 하지 않게
- 출력 위치는 `shared/eval_candidates/`(커밋되지 않는 폴더) — 실제 사용자 질문이 들어 있으므로

## 4. 바꾸는 것
1. `contracts/qa_store.py`: `session_context(trace_id, limit=3)` — 그 턴과 같은 세션에서 앞서 성공한 턴(오래된 것부터). 새 테이블·컬럼 없음
2. 새 `eval/feedback_to_eval.py`: `build_candidates(days, seen)` → 시나리오 목록, `main()` → yaml 파일. 이미 본 요청 번호(`main_eval.yaml`의 source.trace_id + 기존 초안 파일들)는 건너뛴다. 질문이 없는(기록이 지워진) 평가는 건너뛰고 개수를 알린다
3. `eval/run_main_eval.py`: `--file <yaml>`(기본은 지금처럼 main_eval.yaml), `needs_review: true` 문항은 건너뛰고 몇 개 건너뛰었는지 출력
4. `eval/feedback_review.py` 안내문에 다음 단계(feedback_to_eval) 한 줄
5. `apply_guide/03`·`05`(3단계 평가셋): 피드백 → 초안 → 사람 검토 → 평가셋 절차

## 5. 테스트 (LLM 없음)
- 👎 2건(하나는 후속 질문) + 👍 1건 → 초안 2건, 후속 질문 건은 앞 턴이 맥락으로 들어감, 👍는 안 들어감
- 이미 본 요청 번호는 다시 안 만든다(평가셋·초안 양쪽)
- 초안을 yaml로 쓰고 다시 읽으면 러너의 문항 형식으로 읽힌다 / `needs_review` 문항은 러너가 건너뛴다
- 채점기가 `observed_*`·`source`를 무시한다(초안 그대로는 채점 항목이 없다)
- 질문 기록이 없는 평가는 건너뛴다

## 6. 확인
- 지금 쌓인 실제 평가(있다면)로 초안을 한 번 만들어 본다 — LLM 호출 없음

## 7. 하지 않는 것
- 👍를 회귀 문항으로 자동 추가(답의 숫자를 정답으로 삼게 되므로) / 정답 자동 생성 / 분류·담당자 지정(`qa_triage`의 역할)

## 8. 크기
코드·테스트 2시간
