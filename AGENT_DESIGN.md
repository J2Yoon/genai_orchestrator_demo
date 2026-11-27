# 반도체 불량 분석 멀티 에이전트 설계 (Main / DB / 분석 / 설비 코드 생성)

> 참고 원본: `orchestrator/repos/` (agent-contracts, agent-main, agent-db, agent-analysis)
> 원본의 **계층형 위임(에이전트를 툴로 호출) + 공통 계약 + result_id 공유 저장소 + trace_id 추적** 구조를 그대로 가져오고,
> 여기에 **설비 코드 생성 agent(codegen)** 를 추가해 "조회 → 분석 → 코드 생성"이 유기적으로 이어지도록 확장한 설계입니다.

---

## 1. 목표와 범위

| 항목 | 내용 |
|---|---|
| 도메인 | **반도체 불량 분석**: 제품·Lot·Wafer, 공정 Route(step), 공정 이력(어느 설비/챔버에서 언제 진행), 설비 센서 요약(FDC), 결함 검사(Defect Inspection), 수율/EDS Bin, 설비 이벤트(PM·알람), 레시피 |
| 사용자 질문 예 | "LOT A2611-07 수율 보여줘" / "지난주 수율 하락 원인 분석해줘" (공통성 분석 → 원인 설비·챔버 특정) / "ETCH-02 B챔버 RF 파워 드리프트 감지 인터록 C++로 만들어줘" / "불량 원인 분석 결과 기준으로 FDC 인터록 코드 생성해줘" |
| 산출물 | 조회 결과(표/요약), 불량 분석 리포트(결론·수치·근거·한계), **설비 코드(C++)**: 불량이 발생한 공정 설비에 들어갈 FDC(이상 감지)·인터록·센서 전처리 모듈과 그 단위 테스트 |

원본과 같은 핵심 원칙:
- 사용자와 대화하는 것은 **main뿐**. 서브 에이전트는 무상태(stateless).
- 에이전트 사이 공유하는 것은 **계약 하나**(요청/응답 스키마 + result_id 저장 규칙).
- 큰 데이터는 응답 본문이 아니라 **공유 저장소 + `result_id`** 로 전달. LLM은 raw 데이터를 직접 다루지 않고 코드 툴이 다룸.
- 안전장치(read-only, LIMIT, 타임아웃, 샌드박스)는 **프롬프트가 아니라 코드로 강제**.

---

## 2. 전체 구조

```
사용자
  │
  ▼
Main agent (:3700, 외부 노출)  ── 대화 기억(checkpointer), trace_id 생성, 라우팅, 최종 응답
  ├────────────────────────────────► DB agent (:3701)
  ├──► 분석 agent (:3702) ─────────────►  ▲
  └──► 설비 코드 생성 agent (:3703) ──────┘
                │
                └─(result_id / artifact_id 참조로 분석 결과 소비)

공유 저장소 (/shared)
  ├─ results/{날짜}/{result_id}.parquet     ← DB가 씀, 분석·codegen이 읽음
  ├─ analysis/{날짜}/{analysis_id}.json     ← 분석이 씀(임계치·모델 파라미터 등), codegen이 읽음
  └─ artifacts/{날짜}/{artifact_id}/        ← codegen이 씀(코드 파일, 테스트 결과), main이 사용자에게 링크
```

| 에이전트 | 포트 | 역할 | 호출 가능 대상 | 외부 노출 |
|---|---|---|---|---|
| Main | 3700 | 오케스트레이터, 사용자 대화, 다단계 계획 | DB, 분석, codegen | O |
| DB | 3701 | Lot/Wafer·공정 이력·결함·수율·FDC 조회, SQL 생성·검증·실행 | 없음 | X (127.0.0.1) |
| 분석 | 3702 | 수율 추이, 결함 Pareto, 공통성(설비/챔버) 분석, Wafer Map 패턴, FDC 상관, 인터록 기준 도출 | DB | X |
| 설비 코드 생성 | 3703 | 공정 설비용 C++ 코드(FDC·인터록) 생성·정적 검증·재생 테스트 | DB | X |

### 2.1 호출 규칙 (원본 확장)

- 허용 방향: `main → db`, `main → 분석 → db`, `main → codegen → db`. **역방향·수평 호출(분석 ↔ codegen) 금지.**
- 최대 깊이 **2 유지** (`MAX_DEPTH = 2`). codegen이 분석을 직접 부르면 `main → codegen → 분석 → db`로 깊이 3이 되므로 금지.
- 분석과 codegen의 "유기적 연결"은 **직접 호출이 아니라 산출물 참조(`analysis_id`, `result_id`)** 로 이어붙인다. main은 데이터를 중계하지 않고 **ID만 전달**한다.

> 왜 수평 호출을 막는가: 원본 설계(design-decision 4·6장)의 약점인 지연·오류 전파·맥락 손실이 깊이와 함께 곱으로 늘어남. 또 분석 결과는 codegen 외에도 재사용되므로 "저장된 산출물"로 두는 편이 낫다.

---

## 3. 에이전트 간 협업 패턴 (유기적 연결)

### 3.1 패턴 A — 단순 조회
```
사용자 → Main → DB → Main → 사용자
```
"LOT A2611-07 웨이퍼별 수율", "ETCH-02 최근 PM 이력" 같은 해석 없는 조회.

### 3.2 패턴 B — 조회 후 분석
```
Main → 분석 ─(필요 데이터 정의)→ DB ─result_id→ 분석(pandas 계산) → Main
```
분석 결과는 원본처럼 **결론 / 핵심 수치 / 근거 / 가정과 한계** 로 반환하고, 코드에 재사용될 수 있는 구조화 값(원인 설비·챔버, FDC 파라미터 임계치, 정상 범위, 대상 센서 목록)은 `analysis_id` JSON으로 저장한다.

대표 흐름(수율 하락 원인 분석): 수율 낮은 Wafer 추출 → 공정 이력 조회 → **공통성 분석**(불량 Wafer가 공통으로 거친 step·설비·챔버) → 해당 챔버 FDC 센서 비교 → 결함 유형/Wafer Map 패턴으로 근거 보강.

### 3.3 패턴 C — 조회 기반 코드 생성
```
Main → codegen ─(센서 목록·단위·스펙 한계·레시피 설정값)→ DB → codegen(생성·검증) → Main
```
예: "ETCH-02 B챔버 센서 전부 읽어서 레시피 스펙 벗어나면 알려주는 C++ 모듈 만들어줘". codegen은 **실제 DB의 센서명·단위·스펙**을 근거로 코드를 쓴다(센서명 환각 방지의 핵심).

### 3.4 패턴 D — 분석 → 코드 생성 (체인)
```
Main ──① 분석 요청──► 분석 ──► DB
Main ◄── 결론 + analysis_id ──┘
Main ──② 코드 요청 + analysis_id──► codegen ──(필요 시 센서 메타 조회)──► DB
                                     codegen: analysis_id JSON 읽기 → 코드 생성 → 시뮬 테스트(result_id 데이터로)
Main ◄── 코드 요약 + artifact_id ──┘
```
예: "지난주 수율 하락 원인 찾아서, 그 원인 잡는 인터록 코드 만들어줘"
1. 분석: 공통성 분석으로 ETCH-02 B챔버 특정, FDC에서 RF Reflected Power 상승이 원인 → 정상/불량 구간 분리해 인터록 임계치 도출 → `analysis_id` + `result_id`(Wafer별 FDC 데이터, 불량 라벨 포함)
2. codegen: 임계치를 C++ `FdcInterlock` 클래스로 생성 → `result_id` 데이터를 재생해 "불량 Wafer를 몇 장 사전에 막았을지 / 정상 Wafer를 몇 장 잘못 멈췄을지" 시뮬레이션 → 결과와 함께 반환

main은 ①의 수치를 해석하지 않고, ②의 지시문에 **ID와 사용자 요구사항만** 넣는다.

### 3.5 패턴 E — 코드 생성 → 분석 (역체인, 선택)
codegen이 만든 분석용 스크립트(예: 사용자 정의 지표 계산식)를 분석 agent가 쓰게 하고 싶을 때도 같은 방식: codegen이 `artifact_id`를 반환 → main이 분석에 `artifact_id`를 넘김. 분석은 **허용 목록에 등록된 산출물만** 샌드박스에서 실행.

### 3.6 main의 다단계 계획
패턴 D/E 때문에 원본보다 main이 조금 두꺼워진다. 다만 "도메인 판단"이 아니라 **순서 계획**만 한다.
- main 툴: `call_db_agent`, `call_analysis_agent`, `call_codegen_agent` 세 개.
- 시스템 프롬프트 라우팅 기준:
  - 해석 없는 조회 → db
  - 수율·불량 추이/비교/원인/공통성/패턴/임계치 → 분석
  - "코드/스크립트/로직/설정 만들어줘" → codegen
  - "~분석해서 그걸로 코드" → 분석 먼저, 응답의 `analysis_id`를 codegen 지시문에 포함
- 재검토 신호(원본 design-decision 7장): 요청 대부분이 "분석→코드" 고정 순서면 그 경로만 **고정 그래프(LangGraph)** 로 전환.

---

## 4. 공통 계약 (agent_contracts v1.1 제안)

원본 `schemas.py`에 **기본값 있는 선택 필드만 추가**(호환 변경, 마이너 버전).

```python
from typing import Literal
from pydantic import BaseModel

CONTRACT_VERSION = "1.1.0"
MAX_DEPTH = 2
AgentName = Literal["main", "analysis", "db", "codegen"]


class AgentRequest(BaseModel):
    task: str                     # 자기완결적 자연어 지시 (대화 history 금지)
    trace_id: str                 # main이 생성
    depth: int = 0                # 호출마다 +1
    input_refs: list[str] = []    # 참조할 result_id / analysis_id / artifact_id


class Artifact(BaseModel):
    kind: Literal["result", "analysis", "code"]
    id: str
    summary: str                  # 사람이 읽는 한 줄 설명


class AgentResponse(BaseModel):
    status: Literal["ok", "error"]
    result: str = ""              # 요약된 최종 답
    result_id: str | None = None  # (원본 호환) 큰 데이터 참조
    artifacts: list[Artifact] = []  # 신규: 산출물 목록 (result/analysis/code)
    error: str | None = None
    error_kind: Literal["missing_info", "not_allowed", "system", "cancelled"] | None = None  # cancelled: 1.6 (U7 요청 취소)
    # (AgentRequest 쪽) time_budget_s: float | None — 1.7 (M-7): 호출자가 기다려 줄 남은 초. 지나면 하위 agent도 멈추고 system '[시간 초과]'
    # trace_notes의 kind에 '시점' — 1.8 (T1): 읽은 데이터의 반영 시각. Main이 답 머리 '🕒 기준 시점' 줄로 모은다
    error_code: str | None = None   # 1.9 (T4): 실패 원인 코드 — contracts/errors.py 코드표 (AGENT_HTTP·LLM_OVERLOADED·DB_TIMEOUT …)
    error_http: int | None = None   # 원인이 HTTP 응답이면 상태 코드 (501, 529 …)
    caused_by: dict | None = None   # 하위 agent 때문에 실패했으면 가장 아래 원인 {agent, error_code, error_http}
    missing: list[str] = []       # 빠진 항목 (clarification-flow 6.2)


class ProgressEvent(BaseModel):
    trace_id: str
    agent: AgentName
    type: Literal["start", "progress", "done", "error"]
    step: str                     # snake_case
    message: str                  # 사용자용, 40자 이내
    depth: int
    ts: float
    detail: dict | None = None
```

엔드포인트(전 에이전트 공통): `POST /v1/invoke`, `GET /health`. main만 추가로 `POST /internal/events`(진행 이벤트 수신) + 사용자용 SSE.

### 4.1 응답 구성 규칙

| 에이전트 | `result` 구성 | artifacts |
|---|---|---|
| DB | 조회 요약(건수, 컬럼, 기간), 샘플 3행 | `result` |
| 분석 | 결론 / 핵심 수치 / 근거 / 가정과 한계 | `result`(가공 데이터), `analysis`(구조화 파라미터) |
| codegen | 목적 / 대상 설비·챔버·센서 / 검증 결과(빌드·테스트·재생 시뮬) / 가정과 한계 / 적용 전 확인사항 | `code` |

---

## 5. 에이전트별 상세

### 5.1 Main (:3700)
- **한다**: 의도 파악, 라우팅, 다단계 순서 계획, 대화 맥락 → 자기완결 지시문 변환("그 챔버" → "ETCH-02 설비 B챔버", "지난주" → "2026-11-16 ~ 2026-11-22"), 결과 종합, 되묻기.
- **안 한다**: SQL 작성, 분석 방법 결정, 코드 작성/수정, 하위 결과의 수치·코드 재해석.
- 상태: checkpointer(대화 기억)는 main에만. 대화에서 언급된 `analysis_id`/`artifact_id`도 여기 보관 → "아까 그 분석 기준으로 코드 만들어줘" 처리.
- 코드 전달 규칙: codegen이 준 코드는 **원문 그대로** 전달(요약 설명만 덧붙임). 수정 요청은 다시 codegen으로.

### 5.2 DB (:3701)
- **한다**: 스키마·용어 사전 확인, SQL 생성·검증·실행, 큰 결과 Parquet 저장.
- **안 한다**: 해석, 다른 에이전트 호출.
- 강제 안전장치(코드): read-only 계정, SQL 파서로 SELECT만, 허용 테이블 화이트리스트, 강제 LIMIT, 쿼리 타임아웃 30s, 조회 기간 상한(예: Wafer 단위 원시 데이터 31일).
- 지식 원본: 스키마·용어 yaml(`mock_data/ontology/fab_ontology.yaml` — 제품>Lot>Wafer, 공정 step, 설비>챔버, 센서·단위, 결함 코드, Bin 코드, 동의어 "식각 = ETCH", "B챔버 = CH-B").
- 도메인 툴: `list_equipment`, `get_wafer_history(lot_id)`, `get_sensors(eqp_id, chamber)`, `probe_values(column)`(되묻기 후보 제공), `run_sql`.
- codegen이 자주 쓰는 "센서 메타 조회"(센서명, 단위, 데이터타입, 레시피 스펙 LSL/USL)는 **정형 쿼리 템플릿**으로 제공해 LLM SQL 생성을 생략(정확도·속도).

### 5.3 분석 (:3702)
- **한다**: 분석 계획, 필요 데이터 정의, DB 호출(요청당 상한 5회), pandas/scipy 코드 툴로 계산, 해석, 내용 정리, 코드용 파라미터 저장.
- **안 한다**: 사용자 대화, 쿼리 직접 실행, main/codegen 호출, 코드 생성.
- 분석 유형(skill)부터 좁게 시작: ① 수율 추이/Lot·Wafer 비교 ② 결함 Pareto(유형별 기여) ③ **공통성 분석**(불량 Wafer의 step·설비·챔버 편중, 카이제곱/수율 차이) ④ Wafer Map 공간 패턴(Edge/Center/Scratch/Cluster) ⑤ FDC 센서 ↔ 불량 상관 및 인터록 임계치 도출.
- RAG 툴 `search_docs`: 결함 유형 설명, 원인-조치 가이드(Troubleshooting), PM 기준을 근거로 인용.
- `analysis_id` JSON 스키마 예:
```json
{
  "analysis_id": "tr-123-a1",
  "type": "root_cause_fdc_threshold",
  "period": {"from": "2026-11-16", "to": "2026-11-22"},
  "root_cause": {"step": "ETCH_GATE", "eqp_id": "ETCH-02", "chamber": "CH-B",
                 "evidence": "저수율 Wafer 92%가 CH-B 통과, 수율 차 -18.4%p",
                 "sensor": "RF_REFL_PWR", "stat": "mean"},
  "key_numbers": [{"label": "CH-B 수율", "value": 78.12, "unit": "%"}],
  "thresholds": [
    {"sensor": "RF_REFL_PWR", "unit": "W", "warn": 18.0, "alarm": 25.0, "method": "정상 구간 p99 / 불량 구간 p10"}
  ],
  "defect_signature": {"class": "PARTICLE", "map_pattern": "EDGE"},
  "source_result_ids": ["tr-123-r1"],
  "assumptions": ["PM 직후 첫 5장(seasoning) 제외"]
}
```
- v1.3: `root_cause.sensor`·`stat`, `key_numbers` 추가(선택). 원인 분석의 최종 답은 이 기록의 설비·챔버·센서·결함 유형·시작 시점을 담아야 하며 코드가 대조한다 (`docs/conclusion_schema_plan.md`)
- 이 JSON이 분석 ↔ codegen 사이의 **사실상 계약**이므로 스키마를 `agent_contracts`에 함께 둔다.

### 5.4 설비 코드 생성 (:3703) — 신규
- **한다**: 코드 생성 계획, 필요한 설비 정보 정의, DB 호출(센서 메타·레시피 스펙·이력), `analysis_id`/`result_id` 읽기, RAG로 사내 예시 코드 검색, 코드 생성, 정적 검증, 재생 테스트, 산출물 저장.
- **안 한다**: 사용자 대화, 분석 agent 호출, **실제 설비에 쓰기·배포**, 생산 DB 쓰기.
- 지원 타깃: **C++ (C++17, CMake 프로젝트)** 하나로 고정. 생성 단위(좁게 시작):
  ① FDC 인터록 모듈(`FdcInterlock` — Wafer 단위 센서 요약값을 `analysis_id` 임계치로 판정, WARN/HOLD 결정)
  ② 센서 전처리 모듈(step 구간 평균·max·기울기 계산, 결측/스파이크 처리)
  ③ 위 모듈의 GoogleTest 단위 테스트 + 과거 Wafer 데이터 재생 테스트
- 산출물 구조: `include/*.hpp`, `src/*.cpp`, `tests/*_test.cpp`, `CMakeLists.txt`, `sensors.generated.hpp`(DB 센서 메타에서 **코드로 생성**한 센서 상수·단위·스펙 — LLM이 센서명을 직접 쓰지 않게 함).
- 템플릿: 클래스 골격·CMake·테스트 하네스는 고정 템플릿(`mock_data/codegen_templates/`), LLM은 로직 부분만 채움.
- 데이터 입력(데모): 생성 코드는 `ISensorSource` 인터페이스로만 값을 읽음. 기본 구현 `CsvSensorSource`가 `result_id` 데이터를 CSV로 변환한 파일을 읽음. 실제 설비 통신(SECS/GEM 등) 코드는 생성하지 않음.
- 내부 흐름(고정 워크플로 권장 — 원본 DB agent처럼 D 방식):
```
[요구 파싱] → [필요 정보 확인: 빠지면 missing_info]
   → [DB 조회: 센서 메타/레시피 스펙] → [analysis_id 로드(있으면)] → [RAG: 유사 예시 코드 검색]
   → [코드 생성(LLM)] → [정적 검증] ─실패→ 수정 루프(최대 3회)
   → [시뮬레이션 테스트: result_id 데이터 재생] → [산출물 저장 + 요약 반환]
```
- 검증(코드로 강제):
  - **센서 대조**: 코드에 등장한 모든 설비·챔버·센서명이 DB 조회 결과에 존재하는지 검사. 없으면 실패.
  - 단위 일치, 임계치가 레시피 스펙(LSL/USL)과 모순되지 않는지.
  - 빌드 검사: 샌드박스에서 `cmake` + `g++/clang++ -std=c++17 -Wall -Wextra -Werror`로 컴파일. 실패 시 컴파일러 메시지를 수정 루프에 입력.
  - 정적 분석: `clang-tidy`(bugprone-*, cppcoreguidelines-*), `cppcheck`. 테스트는 AddressSanitizer/UBSan 빌드로 실행.
  - 테스트: GoogleTest 단위 테스트 + `result_id` 데이터를 CSV로 변환해 재생하는 테스트(불량 Wafer 사전 차단 수 / 정상 Wafer 오차단 수 집계).
  - 금지 패턴: `system()`/`popen`, 소켓·파일 쓰기(허용 경로 외), raw `new/delete`, 설비 쓰기 API 호출, 무한 루프 → 차단 목록(정규식 + clang-tidy 커스텀 검사).
  - 실행은 네트워크 차단 샌드박스(컨테이너, CPU/메모리/시간 제한)에서만.
- 반환에는 항상 **"현장 적용 전 확인사항"**(담당 엔지니어 검토, 시운전 필요) 포함.

---

## 6. 정보 부족(되묻기) 흐름

원본 `clarification-flow.md`의 원칙 그대로, `error_kind="missing_info"` + `missing` 필드 사용.

| 상황 | 처리 |
|---|---|
| 대상 미특정("그 설비", "그 Lot") | DB가 후보 반환 → main이 사용자에게 선택 요청 |
| 기간 없음 | 기본값 적용(분석: 최근 14일, 조회: 최근 7일) + 가정 명시. 기본값 정하기 어려울 때만 되묻기 |
| 제품 미지정 | 제품이 1개면 기본 적용, 여러 개면 후보와 함께 되묻기 |
| codegen 생성 단위 모호(알람 판정인지 수집 모듈인지) | codegen이 **DB 호출 전에** 먼저 확인 → `missing=["생성할 모듈 종류"]` (언어는 C++ 고정이라 묻지 않음) |
| 분석이 채울 수 있는 누락 | 분석/codegen이 자기 지시문으로 보완 재요청 (DB 호출 상한에 포함) |
| 되묻기 상한 | 같은 질문 2회 초과 시 종료 안내 |

`missing_info`는 실패 로그·에러율 알림에서 제외, 진행 표시는 "확인이 필요합니다".

---

## 7. 공유 저장소 규칙

| 종류 | 경로 | 쓰는 쪽 | 읽는 쪽 | 형식 |
|---|---|---|---|---|
| 조회 결과 | `/shared/results/{날짜}/{result_id}.parquet` | DB | 분석, codegen | Parquet+snappy |
| 분석 산출물 | `/shared/analysis/{날짜}/{analysis_id}.json` | 분석 | codegen, main(요약만) | JSON(스키마 고정) |
| 코드 산출물 | `/shared/artifacts/{날짜}/{artifact_id}/` (`code.*`, `test_report.json`, `meta.json`) | codegen | main(링크 제공), 분석(허용 시) | 파일 |

- ID 형식: `{trace_id}-{r|a|c}{난수}` → 접두어로 요청 추적, 종류 식별.
- 쓰기는 임시 파일 → rename(원자적). 50행 이하 결과는 응답에 직접.
- 보관: results 24h, analysis 7일, artifacts 30일(사용자가 받아갈 시간). 날짜 폴더 단위 정리.
- docker면 같은 볼륨을 네 컨테이너에 마운트, 쓰기 권한은 각 소유 폴더만.

---

## 8. 타임아웃 · 상한

| 구간 | 값(임시) |
|---|---|
| DB 쿼리 | 30s |
| → DB agent 호출 | 60s |
| → 분석 agent 호출 | 180s |
| → codegen agent 호출 | 240s (생성 + 검증 루프 + 시뮬) |
| 사용자 → Main | 300s (패턴 D는 단계별 응답 스트리밍으로 체감 시간 완화) |
| 분석의 DB 호출 | 요청당 5회 |
| codegen의 DB 호출 / 수정 루프 | 요청당 3회 / 3회 |

- 재시도는 **호출하는 툴 계층 한 곳**(각 `call_*_agent`의 인프라 실패 1회)에서만.
- 각 에이전트 `recursion_limit` 설정.
- 패턴 D는 main 300s 안에 분석 180s + codegen 240s가 안 들어가므로, **각 단계를 별도 턴처럼 스트리밍**하거나 main 예산을 600s로 늘리는 것 중 결정 필요(10장).

---

## 9. 추적 · 로깅 · 진행 스트리밍 · 보안

- **trace_id**: main 생성, `contextvars`로 모든 하위 호출에 전파. 로그(JSON)에 trace_id, depth, 호출자, 소요시간, 성공 여부.
- **실패 로그**: DB는 생성 SQL, codegen은 생성 코드·검증 실패 사유를 로그에만 남김(응답·진행 메시지엔 미포함).
- **진행 스트리밍**: 각 툴 함수 첫 줄에서 `emit` → main `/internal/events` → trace_id별 큐 → 사용자 SSE. 하위 이벤트를 중계하지 않음, emit 실패가 작업을 막지 않음. codegen step 예: `fetch_sensor_meta`, `search_examples`, `generate_code`, `validate`, `simulate`.
- **보안**: main만 외부 노출, 나머지 `127.0.0.1` 바인딩. DB read-only. codegen 샌드박스는 네트워크·설비 접근 차단. 생성 코드는 **사람 검토 전 자동 배포 금지**(설계상 배포 툴 자체를 두지 않음).

---

## 10. 결정할 항목

| 항목 | 상태 |
|---|---|
| 깊이 2 유지 + 분석↔codegen은 ID 참조 체인 (이 문서 제안) | 제안 |
| 계약 v1.1 필드(`input_refs`, `artifacts`, `error_kind`, `missing`) | 제안 |
| `analysis_id` JSON 스키마를 계약에 포함 | 제안 |
| codegen 지원 타깃 | **확정: C++** |
| C++ 표준·컴파일러·빌드 도구 | **확정: C++17, GCC/Clang, CMake, GoogleTest** |
| 생성 코드가 붙을 대상 런타임/통신 | **확정(데모): 실제 설비 통신 없음.** 입력은 `ISensorSource` 인터페이스 뒤에 두고, 데모 구현은 `result_id` 데이터를 변환한 CSV를 읽는 `CsvSensorSource`. 실제 연동(SECS/GEM, FDC 시스템 등)은 인터페이스 구현만 추가하면 되도록 열어둠 |
| 도메인 | **확정: 반도체 불량 분석** (codegen은 해당 공정 설비용 C++) |
| RAG 소유 | **확정: 분석·codegen이 각자 `search_docs` 툴 보유** (별도 RAG agent 없음 — 호출 깊이 증가 방지). 문서: `mock_data/rag_docs/`, 예시 코드: `mock_data/rag_code/` |
| 패턴 D의 main 시간 예산(300s 유지+스트리밍 / 600s) | 미정 |
| 설비 ontology yaml 위치와 소유자 | 미정 |
| 재시도 계층, 배포(compose/systemd), 민감 컬럼 | 원본과 동일하게 미결정 |

---

## 11. 구현 순서 (제안)

1. **계약**: `agent_contracts` v1.1 + `analysis_id` 스키마 + 계약 테스트, 4개 에이전트 mock 서버.
2. **DB**: fab ontology yaml, 센서 메타 템플릿 쿼리, 안전장치, result_id 저장. (mock 데이터: `mock_data/`)
3. **분석**: 유형 2개(추이, 이상 임계치)부터, `analysis_id` 저장.
4. **codegen**: C++ 빌드 샌드박스(컨테이너) → FDC 인터록 모듈 1종 → 센서 대조·컴파일·clang-tidy 검증 → GoogleTest 재생 테스트 → 센서 전처리 모듈 확장.
5. **Main**: 라우팅 3갈래 + 패턴 D 체인 + 되묻기 + 스트리밍.
6. **평가셋**: 패턴 A~D별 질문 10개씩, 라우팅 정확도·원인 설비 적중률·센서명 환각률·시뮬 통과율 측정.

### 레포 구성(원본과 동일하게 에이전트별 분리)
```
final_project/
├─ agent-contracts/   # 스키마, analysis_id 스키마, docs, mock, deploy(compose)
├─ agent-main/
├─ agent-db/
├─ agent-analysis/
└─ agent-codegen/     # 신규: generators/, validators/, sandbox/(C++ 빌드 이미지), templates/(C++ 클래스·CMake·gtest)
```
