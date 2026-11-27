# 분석 결론에 여러 발견 담기 plan (2026-11-27)

> **상태: 데모에는 적용하지 않음 (사용자 결정 2026-11-27).** 확인 수단이 가상 데이터의 P2 문항뿐이라 이 데이터에 대한 과적합이 되고, 채점기(7절)도 바꾸지 않기로 했다.
> 설계는 회사 프로젝트를 만들 때 참고한다 — `apply_guide/05_adapt_to_your_data.md` 5-2에 "결론은 처음부터 목록으로"로 반영.

## 0. 목적
한 질문에 답이 여러 개일 때(수율 하락 구간이 둘, 원인이 구간마다 다름) 분석 결론 기록이 **모두** 담게 한다.
지금은 원인 칸이 하나라 agent가 하나를 골라 넣고, 나머지는 문장에만 남는다.
데이터 종류와 무관한 구조 개선 — 회사 데이터(수율·불량·테스트)에서도 "문제가 여러 개"는 그대로 생긴다.

## 1. 근거 (B45 재평가, P2 ×5)
- 질문: "2026-11-02 ~ 2026-11-22 기간 중 수율이 떨어진 구간을 찾고 그 원인을 분석"
- 데이터에는 하락 구간이 실제로 둘: 11-08~09(CMP-01 쪽), 11-16~22(ETCH-02 CH-B)
- 5회 중 4회가 두 구간을 모두 찾음. 그런데 기록의 원인 칸에 앞 구간을 넣은 경우 2회, 시작일을 앞 구간으로 쓴 경우 1회 → 평가 오답
- 즉 agent가 틀린 게 아니라 **기록이 담을 자리가 없어서** 정보가 깎였다

## 2. 스키마 (계약 v1.4, 선택 필드 추가 = 호환)
`contracts/analysis_schema.py`
```python
class Finding(BaseModel):
    label: str = ""                    # "구간 1" 같은 짧은 이름
    period: Period                     # 이 발견이 해당하는 기간
    verdict: Verdict                   # cause_found / no_effect / inconclusive
    root_cause: RootCause | None = None
    onset: str | None = None
    defect_signature: DefectSignature | None = None
    key_numbers: list[KeyNumber] = []
    primary: bool = False              # 대표 발견 (하나만)

class AnalysisRecord:
    ...기존 필드 그대로...
    findings: list[Finding] = []       # v1.4
```
- **위 칸(root_cause·onset·verdict·defect_signature)은 그대로 둔다 = 대표 발견.** codegen·Main·옛 기록이 그대로 동작한다.
- 저장할 때 코드가 맞춘다:
  - `findings`가 있으면 대표(primary, 없으면 cause_found 중 첫 번째, 그것도 없으면 첫 번째)의 값으로 위 칸을 채운다 — agent가 두 군데를 따로 써서 어긋나는 일을 막는다
  - `findings`가 없으면(발견 하나) 지금처럼 위 칸만 쓴다. 읽는 쪽은 `record.all_findings()`로 항상 목록으로 본다(없으면 위 칸으로 1건 만들어 돌려줌)
- 발견은 최대 5개 (그 이상이면 범위를 좁히라는 뜻)

## 3. 저장 검사 (`agents/analysis_agent/tools.py`)
지금 검사를 **발견마다** 적용한다 (새 규칙 없음, 반복만):
- cause_found면 root_cause·onset 필수 / 이름 → ID 정규화 / 이름이 조회 데이터에 있는지 / key_numbers 근거 대조
- 추가 2개: primary가 둘 이상이면 거절 / 발견끼리 기간이 완전히 같고 원인도 같으면 중복으로 거절
- 대표 선택 기준은 도구 설명에 한 줄: "질문이 하나를 물으면 그것, 아니면 영향(수율 하락)이 가장 큰 것"

## 4. 답 대조 (`handler.py: record_gaps`)
- 지금: 대표 원인의 설비·챔버·센서·결함·시작일이 답에 있는가
- 바꿈: **모든 발견**에 대해 같은 검사. 빠지면 "구간 2의 원인 챔버 CH-B가 답에 없다"처럼 발견 이름과 함께 요청
- 수정 요청은 지금처럼 한 번, 빠진 항목을 묶어서

## 5. 읽는 쪽
| 곳 | 지금 | 바꿈 |
|---|---|---|
| codegen `facts.py` | 위 칸 root_cause·thresholds | 그대로(대표 발견). cause_found 발견이 둘 이상이고 지시문이 대상을 말하지 않으면 **정보 부족**으로 "어느 원인으로 만들까요? 후보: …" — 조용히 대표로 만들지 않는다 |
| Main `suggest.py` (다음 질문 추천) | 위 칸 | 발견이 여럿이면 발견별 추천 1개씩(최대 3) |
| 분석 `notes.py` (판단 근거) | — | "발견 N건" 한 줄 |
| 화면 | 변경 없음 | — |

## 6. 프롬프트·skill
- `SAVE_ANALYSIS_DOC`: findings 형식과 예시(중립 값), "구간·대상마다 결론이 다르면 findings에 나눠 적는다. 하나면 findings를 쓰지 않는다"
- `skills/root_cause_commonality.md`, `yield_trend.md` 결과 구성에 같은 한 줄
- 답 형식: 발견이 여럿이면 결론 첫 줄에 "발견 N건"을 쓰고 발견별로 한 문단

## 7. 평가 (결정 필요 — 평가 기준 변경)
`eval/analysis_grade.py`
- 지금: 위 칸(대표)만 기대값과 비교
- 제안: **발견 중 하나가** 기대 조건(root_cause 세 칸 + onset)을 **함께** 만족하면 통과. verdict는 그 발견의 verdict로
- 기대값 자체(P2 = ETCH_GATE/ETCH-02/CH-B, onset 11-16 ±2)는 **바꾸지 않는다**. "ETCH 원인을 찾아 기록했는가"는 그대로 요구하고, "다른 구간도 함께 기록했다"를 오답으로 치지 않는 것만 달라진다
- 이유: 데이터에 실제로 있는 두 번째 사실을 기록했다고 틀리게 채점하는 것은 평가 문제 (bug_log에 "평가 문제"로 기록)
- 느슨해지는 위험: 발견을 여러 개 던져 하나를 맞히는 식 → 발견 최대 5개 + 발견마다 이름·숫자 근거 대조가 있어 지어내기 어렵다. 추가로 "기대와 **모순되는** 발견(같은 기간에 다른 원인)"이 있으면 실패로
- 발견이 하나인 문항(P1·D1 등)은 결과가 달라지지 않는다 — 테스트로 확인

## 8. 바꾸는 파일
- `contracts/analysis_schema.py` (v1.4), `AGENT_DESIGN.md` 5.3
- `agents/analysis_agent/tools.py`, `handler.py`, `ids.py`(발견마다 정규화), `notes.py`, skills 2개
- `agents/codegen_agent/facts.py`, `agents/main_agent/suggest.py`
- `eval/analysis_grade.py` (7번 승인 시)
- `tests/analysis_agent/test_multi_finding.py` (새), `tests/test_analysis_eval.py`, codegen·main 테스트 보강
- `docs/bug_log.md` (B45 갱신), `apply_guide/03`·`05`(결론 칸 예시를 목록 구조로)

## 9. 테스트 (LLM 없음)
- 옛 기록(findings 없음)이 그대로 읽히고 `all_findings()`가 1건을 돌려준다
- findings 2건 저장 → 위 칸이 대표 값으로 채워진다 / primary 2개 거절 / 중복 거절 / 발견별 이름·숫자 대조
- 답 대조: 둘째 발견의 챔버가 답에 없으면 수정 요청에 발견 이름이 나온다
- codegen: cause_found 2건 + 대상 없는 지시문 → missing_info(후보 포함) / 대상이 있으면 그 발견으로
- 채점기: 기대 발견이 둘째에 있어도 통과 / 한 발견이 설비만, 다른 발견이 시작일만 맞으면 실패(함께 만족해야) / 발견 1건 문항은 예전과 같은 결과

## 10. 확인
- 분석 P2 ×5 재평가 (실제 LLM, 비용 — 돌리기 전에 묻는다). 목표: 원인·시작일 오답(이번 2/5·3/5) 해소. **센서 언급 누락(3/5)은 이 변경으로 해결되지 않는다** — 데모 데이터 특유 문제로 남긴다
- P1·D1 회귀 1회씩

## 11. 위험
- 발견이 늘면 답과 수정 요청이 길어져 시간(지금 274~369초, 한도 360초)이 더 든다 → 발견 최대 5개, 수정 1회 유지. 시간 문제 자체는 별도 과제
- agent가 발견 하나짜리 질문에도 findings를 쪼개 쓸 수 있다 → 프롬프트 규칙 + 중복 거절. P1·D1로 확인
- 대표 선택이 흔들릴 수 있다 → codegen은 여러 건이면 되묻게 해서 대표에 기대지 않는다

## 12. 크기
코드·테스트 반나절, 평가 P2 ×5 약 30분
