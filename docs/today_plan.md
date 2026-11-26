# M-5. "오늘"을 요청마다 정하고 하위 agent와 맞추기 — 개발 계획

> **결정 (2026-11-26): 이 데모에서는 구현하지 않는다.** 데모·평가는 가상 데이터 기간(11-02~11-23)과 평가 정답 때문에
> 오늘을 `FAB_TODAY=2026-11-24`로 고정해서 쓰고, 이 계획은 **회사 프로젝트 적용용 참고**로 남긴다
> (`apply_guide/03_build_guide.md` 주의점 "상대 날짜" 행, `apply_guide/01` 데모 전용 목록).

## 1. 문제
- LLM이 요일 계산을 틀려서 코드가 **날짜 표**(오늘·어제·지난주·이번달 …)를 계산해 시스템 프롬프트에 넣는다.
- 그런데 "오늘"이 정해지는 시점이 agent마다 다르고, 대부분 **기동할 때 한 번**이다.

| agent | 지금 | 실제 날짜로 운영하면 |
|---|---|---|
| Main | `get_agent()`가 처음 만들 때 프롬프트에 날짜 표 고정 (`lru_cache(1)`) | 자정을 넘겨도 기동한 날 기준 → "어제"·"지난주"가 조용히 하루씩 밀림 |
| 분석 | 같음 (`lru_cache(1)`). 계획 단계(planner)는 요청마다 `today()` | 프롬프트와 계획 단계가 서로 다른 "오늘"을 쓸 수 있음 |
| DB | 날짜별로 다시 만듦 (`lru_cache(4)`, 날짜가 키) — 구조는 맞음 | `today()`가 환경변수 없을 때도 기본값 `2026-11-24`를 돌려줘 실제 날짜로 못 넘어감 (**작은 버그**) |

- 또 세 agent가 "오늘"을 **각자** 정한다 → 서버 시간대가 다르거나 자정 근처 요청이면 Main은 11-24, DB는 11-25로 다른 "지난주"를 쓸 수 있다.
- 데모는 `FAB_TODAY=2026-11-24` 고정이라 안 보인다. 회사에서는 실제 날짜로 돌리므로 바로 생긴다.

## 2. 방식
### 2-1. "오늘"은 한 곳에서, 요청 시작 때 한 번
- `contracts/dates.py` (새, Main의 `dates.py`를 옮김 — 분석도 이미 가져다 쓰고 있음)
  - `fab_today()`: `FAB_TODAY`가 있으면 그 값(데모·평가 재현), 없으면 **사내 시간대**(`FAB_TZ`, 기본 Asia/Seoul)의 오늘
  - `date_facts`·`date_table`은 그대로 이동
- Main이 요청을 받을 때 `fab_today()`를 **한 번** 정하고, 그 요청이 끝날 때까지 그 값을 쓴다 (요청 도중 자정을 넘어도 한 요청 안에서는 같은 날).

### 2-2. 하위 agent에 같은 "오늘"을 전달 — 계약 1.9.0
- `AgentRequest.today: str | None` (선택 필드, 기존 호환) — M-7의 `time_budget_s`와 같은 방식
- `contracts/context.py`에 요청 문맥 `today` 추가 → `client.call_agent`가 자동으로 실어 보내고, 서버 입구가 받아서 문맥에 넣는다. 분석 → DB 중첩 호출도 그대로 전파
- 하위 agent의 `today()`는 **문맥 값 → 없으면 `fab_today()`** (평가 스크립트처럼 직접 부르는 경우)

### 2-3. 날짜 표가 든 프롬프트는 날짜별로 다시 만든다
- 처음엔 날짜 표를 매 턴 메시지 쪽으로 옮기려 했으나, 그러면 **대화 기억에 턴마다 표가 쌓인다**(턴당 약 150토큰). 대신 DB agent가 이미 하는 방식으로 통일:
  - Main·분석: agent 캐시의 키에 날짜를 넣는다 (`get_agent(today)`, `lru_cache(maxsize=2)`)
  - Main은 대화 기억 저장소(SQLite checkpointer)를 **하나만 만들어 공유** → 날짜가 바뀌어 agent를 새로 만들어도 대화는 이어진다
- 장점: 하루 동안 시스템 프롬프트가 같다 → 나중에 프롬프트 캐싱을 켜도 잘 맞는다

### 2-4. DB agent 기본값 버그
- `os.getenv("FAB_TODAY", "2026-11-24") or date.today()` → 기본값 때문에 `date.today()`에 닿지 않음 → 문맥 → `fab_today()` 순서로 교체
- 데모 실행 스크립트·`.env.example`에는 `FAB_TODAY=2026-11-24`를 명시해 데모 동작은 그대로 (지금은 코드 기본값에 기대고 있음)

## 3. 바꾸는 파일
- `contracts/dates.py`(새), `contracts/context.py`, `contracts/client.py`, `contracts/server.py`, `contracts/schemas.py`(1.9.0)
- `agents/main_agent/agent.py`·`server.py`·`prompts.py`·`dates.py`(→ contracts로 이동, 기존 import는 남겨 두기)
- `agents/analysis_agent/agent.py`·`handler.py`·`prompts.py`, `agents/db_agent/agent.py`·`handler.py`
- `.env.example`, `README.md`(FAB_TODAY 설명), `AGENT_DESIGN.md`
- 테스트 `tests/test_today.py`

## 4. 테스트
- `fab_today()`: FAB_TODAY 있으면 그 값 / 없으면 지정 시간대의 오늘 (시계 고정)
- 문맥 전파: Main 문맥의 today가 `call_agent` 요청에 실리고, 서버가 받아 문맥에 넣고, 중첩 호출에도 이어짐
- 하위 agent `today()`: 요청에 today가 있으면 그 값(자기 FAB_TODAY·시계보다 우선), 없으면 `fab_today()`
- Main: 날짜가 바뀌면 다른 날짜 표의 agent를 쓰고, **같은 세션의 대화 기억은 이어짐** (가짜 모델 + 공유 checkpointer)
- DB 기본값 버그: FAB_TODAY 없으면 실제 날짜
- 기존 평가·테스트 그대로 통과 (FAB_TODAY 고정 경로)
- 브라우저 확인은 필요 없음(데모 화면 변화 없음) — `FAB_TODAY`를 지우고 Main만 띄워 날짜 표가 실제 오늘인지 로그로 확인

## 5. 위험
- 계약 1.9.0 — 모든 agent가 같은 코드라 같이 재시작하면 문제없음. 옛 호출자(today 없음)는 각자 `fab_today()`로 지금과 같다.
- 시간대: 서버 OS 시간대가 아니라 `FAB_TZ`로 정한다(서버가 UTC여도 사내 날짜 기준). Windows에는 시간대 DB가 없을 수 있어 `tzdata` 패키지가 필요할 수 있다 → 의존성 확인.

## 6. apply_guide 반영
- `03` 주의점: "상대 날짜는 코드가 계산한 표로, '오늘'은 요청마다 한 곳에서 정해 하위 agent에 전달. 데모의 날짜 고정(FAB_TODAY)은 옮기지 말 것"
- `01` "데모라서 그런 것"에 이미 고정 기준일이 있음 — 회사에서는 실제 날짜 + 사내 시간대라고 보강

## 7. 크기
반나절
