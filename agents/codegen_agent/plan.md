# 설비 코드 생성 agent 개발 계획

상위 계획: [`../../plan.md`](../../plan.md) 5단계 / 설계: [`../../AGENT_DESIGN.md`](../../AGENT_DESIGN.md) 3.3·3.4·5.4장
준비된 자산: `mock_data/codegen_templates/`(고정 템플릿·금지 패턴), `mock_data/rag_code/`(사내 예시 C++ 5개), `TOOL_DOC.md`(초안)
환경: GCC 16.2(MinGW), CMake 4.4, Ninja 1.13 설치됨. Docker 없음.

> 데모의 마지막 고리: 분석 agent가 남긴 `analysis_id`(원인 ETCH-02/CH-B/RF_REFL_PWR, WARN·HOLD 임계치)를 받아
> **빌드되고 테스트를 통과하며, 과거 데이터를 재생했을 때 불량 웨이퍼를 미리 막는** C++ 인터록 모듈을 만든다.

---

## 1. 역할

| 한다 | 안 한다 |
|---|---|
| 요구 해석, 필요한 설비 정보 조회(DB), `analysis_id` 읽기, 예시 코드 검색, C++ 생성, 정적 검사·빌드·테스트·재생 검증, 산출물 저장 | 사용자와 대화, 분석 agent 호출, **실제 설비 쓰기·배포**, 레시피 변경, 임계치를 스스로 정하기(분석 결과나 사용자 지정값만 사용) |

- 호출자: main(depth 1). DB agent만 호출(depth 2). `:3703`, `127.0.0.1` 전용. 무상태.
- 언어: **C++17**, CMake, GoogleTest. 입력은 `ISensorSource` 인터페이스 뒤(데모 구현은 CSV). 설비 통신 코드는 만들지 않는다.
- 결과 구성(고정): **목적 / 대상(설비·챔버·센서) / 임계치와 출처 / 검증 결과(빌드·테스트·재생) / 가정과 한계 / 적용 전 확인사항** + 산출물 `code`(artifact_id).

---

## 2. 흐름 — 고정 워크플로 (자유 루프 아님)

DB agent는 자유 루프로 시작했지만, 코드 생성은 순서가 정해져 있고(조회 → 생성 → 검증 → 수정) 검증을 건너뛰면 안 되므로
**코드가 순서를 정하고 LLM은 두 곳(해석, 코드 채우기)에서만** 쓴다 (원본 migration-plan의 고정 그래프 방식, 설계 5.4).

```
POST /v1/invoke (task, refs=[analysis_id?])
 ① 요구 해석 ─ LLM 1회 (구조화 출력 → CodeRequest)
     모듈 종류 / 대상 설비·챔버·공정·센서 / 판정 조건(WARN·HOLD·연속 N중 M) / 임계치 출처(analysis | 사용자 지정) / missing
     ├ 배포·설비 적용·레시피 변경 요청 → not_allowed
     └ missing(대상·센서·조건 없음) → missing_info (DB 호출 없음)
 ② 사실 수집 ─ 코드
     - refs의 analysis_id 로드 → 임계치·원인 설비·챔버 (task의 숫자보다 analysis가 우선)
     - DB agent: 센서 메타·레시피 스펙(템플릿 sensor_meta), 설비·챔버 존재 확인
     - 없는 센서·설비 → missing_info + 후보 (센서명 환각 차단)
 ③ 헤더 생성 ─ 코드: sensors.generated.hpp (DB 메타로, LLM 아님)
 ④ 예시 검색 ─ 코드: rag_code에서 모듈 종류에 맞는 참고 구현 1~2개
 ⑤ 코드 채우기 ─ LLM 1회 (구조화 출력 → 템플릿 빈칸: CLASS_NAME, CLASS_DOC, EVALUATE_BODY, CTOR_VALIDATION, EXTRA_*, TEST_CASES)
 ⑥ 정적 검사 ─ 코드: 금지 패턴, 센서·설비 이름 대조, 임계치가 사실과 같은지(코드의 숫자 = analysis/사용자 값)
 ⑦ 빌드·테스트 ─ 코드: cmake + g++ -Werror, 단위 테스트 실행
 ⑧ 재생 ─ 코드: 과거 FDC 데이터 + 불량 라벨로 replay 실행 → 사전 차단 수 / 정상 오차단 수
     ⑥~⑧ 실패 → 오류 원문을 붙여 ⑤로 (최대 3회), 초과 시 마지막 오류와 함께 system 오류
 ⑨ 저장·응답 ─ 산출물 폴더(코드 + test_report.json + replay.json + meta.json) → code artifact, 요약은 코드가 측정값으로 작성
```

LLM 호출: 보통 2회(①⑤), 실패 시 +수정 횟수. 숫자(검증 결과·재생 수치)는 전부 코드가 측정한 값으로 응답을 만든다 — LLM이 결과를 요약하지 않는다.

---

## 3. 구성 요소

### 3.1 모듈 종류 (좁게 시작)
| kind | 내용 | 템플릿 |
|---|---|---|
| `fdc_interlock` | 센서 하나(요약값 mean/max)를 WARN/HOLD로 판정, HOLD는 최근 N장 중 M장 | `interlock.*.tmpl` (있음) |
| `spec_monitor` | 공정 센서 여러 개를 레시피 LSL/USL로 판정, 벗어나면 WARN | `interlock.*.tmpl` 확장 (EXTRA 슬롯) |
| (보류) `preprocess` | 센서 전처리(구간 평균·스파이크 처리) | 이번 범위 밖 |

### 3.2 ① 요구 해석 (`parser.py`)
```python
class CodeRequest(BaseModel):
    request_type: Literal["generate", "deploy", "modify_recipe"]
    kind: Literal["fdc_interlock", "spec_monitor"]
    eqp_id: str | None; chamber: str | None; step_id: str | None
    sensors: list[str]                      # 사용자 표현 그대로 (반사전력 → RF_REFL_PWR 정규화는 ②에서 DB 메타로)
    stat: Literal["mean", "max"] = "mean"
    warn: float | None; hold: float | None  # 사용자가 숫자를 직접 준 경우만
    window: int = 3; min_hits: int = 2
    use_analysis: bool                      # refs/문맥상 분석 결과 기준인가
    missing: list[str]
```
- 임계치 우선순위: **analysis_id > 사용자 지정 > 없음(missing)**. spec_monitor는 레시피 스펙을 쓰므로 임계치 불필요.

### 3.3 ② 사실 수집 (`facts.py`)
- `contracts.store.load_analysis(ref)` → `root_cause`, `thresholds`(센서·warn·hold·window·min_hits·recipe_usl)
- `call_agent("db", "공정 S의 센서 메타와 레시피 스펙(sensor_id, 단위, target, LSL, USL) 조회")` → 템플릿 쿼리 결과 파싱
- `call_agent("db", "설비 E 챔버 C 존재 확인")` 또는 ②의 결과로 대조
- 센서명 정규화: 사용자 표현 → DB 메타의 sensor_id/sensor_name/별칭으로 매칭, 실패하면 후보와 함께 missing_info
- 재생용 데이터: analysis의 `source_result_ids` 중 FDC 데이터가 있으면 재사용, 없으면 DB agent에 "설비 E 챔버 C 공정 S 웨이퍼별 센서 X mean·max, track_in, 수율" 1회 요청

### 3.4 ③ `sensors.generated.hpp` (`headergen.py`)
- DB 메타로 `inline constexpr SensorMeta kRfReflPwr{"ETCH","RF_REFL_PWR","W",10,0,30};` 생성. 생성 코드는 센서명을 문자열로 쓰지 않고 이 상수를 쓴다.

### 3.5 ④ 예시 검색
- `rag/index.py`를 확장해 `rag_code/`의 C++ 파일도 색인(파일 단위 청크, 머리 주석의 doc_id·tags 사용).
- `fdc_interlock` → `cmp_pad_temp_interlock.hpp`(표준 구조) + `consecutive_judge.hpp`, `spec_monitor` → `cvd_spec_checker.cpp`.

### 3.6 ⑤ 코드 채우기 (`generator.py`)
- 고정 템플릿의 **빈칸만** 채운다(파일 구조·CMake·재생 main은 LLM이 바꾸지 않음).
- 입력: 사실(센서 메타·임계치·출처), 참고 예시, 사내 코드 규칙(rag_code/README), 이전 시도의 오류(수정 루프일 때).
- 출력(구조화): `class_name`, `class_doc`, `evaluate_body`, `ctor_validation`, `extra_config`, `extra_members`, `test_cases`.

### 3.7 ⑥ 정적 검사 (`checks.py`)
| 검사 | 실패 시 |
|---|---|
| `forbidden_patterns.yaml` 정규식(시스템 호출, 소켓, 파일 쓰기, raw new/delete, 설비 쓰기 API, 무한 루프, 로직 내 센서명 하드코딩) | ⑤로 (사유 첨부) |
| 코드에 나온 설비·챔버·센서가 사실과 정확히 일치 | ⑤로 |
| 테스트·재생에 넣는 임계치 숫자 = 사실의 임계치 | ⑤로 |

### 3.8 ⑦⑧ 빌드·테스트·재생 (`builder.py`)
- 작업 폴더: 요청마다 임시 폴더(`shared/build/{trace_id}/`) → 성공하면 산출물만 저장소로.
- **GoogleTest는 한 번만 빌드해 캐시**(`shared/.deps/gtest/`, CMake `find_package(GTest)` + `CMAKE_PREFIX_PATH`) → 요청마다 gtest를 다시 받거나 빌드하지 않음 (첫 준비는 `python -m agents.codegen_agent.setup_deps`).
- 빌드: `cmake -G Ninja -DFAB_SANITIZE=OFF` (MinGW는 ASan 미지원) → `ninja` → 테스트 실행파일 → `replay.exe fdc.csv labels.csv`.
- 실행 격리(데모 한정): 임시 폴더, 환경변수 최소화(API 키 제거), 단계별 타임아웃(구성 60초, 빌드 90초, 테스트·재생 각 20초), 금지 패턴 검사를 통과한 코드만 컴파일.
- 재생 결과 기준(`fdc_interlock_policy.md`): 정상 웨이퍼 오차단 ≤ 0.5%. 넘으면 응답에 경고(임계치는 분석 agent 몫이라 codegen이 바꾸지 않음).

### 3.9 시간·상한
| 항목 | 값 |
|---|---|
| 호출자 타임아웃 | 240초 (`contracts.config`) — 분석(300초)보다 짧게 유지 |
| 요청 예산 | 210초 |
| 수정 루프 | 최대 3회 |
| DB 호출 | 요청당 3회 |

---

## 4. 파일 구조
```
agents/codegen_agent/
├─ plan.md, TOOL_DOC.md (초안 → 구현 후 갱신)
├─ __main__.py, handler.py (고정 워크플로)
├─ parser.py      ① 요구 해석
├─ facts.py       ② 사실 수집 (analysis_id, DB 메타, 재생 데이터)
├─ headergen.py   ③ sensors.generated.hpp
├─ generator.py   ⑤ 템플릿 채우기 (LLM)
├─ checks.py      ⑥ 정적 검사
├─ builder.py     ⑦⑧ 빌드·테스트·재생
├─ setup_deps.py  GoogleTest 1회 빌드·캐시
├─ settings.py, state.py
rag/index.py      rag_code 색인 추가
mock_data/codegen_templates/   CMake를 find_package(GTest) 방식으로 수정, spec_monitor용 슬롯
tests/codegen_agent/           가짜 LLM(정해진 빈칸) + 실제 빌드
eval/codegen_eval.yaml + eval/run_codegen_eval.py + eval/codegen_grade.py
```

---

## 5. 작업 순서

| # | 작업 | 완료 기준 |
|---|---|---|
| G0 ✅ | **평가셋** `eval/codegen_eval.yaml` 8문항 + `eval/codegen_grade.py` + `python -m eval.run_codegen_eval`. 채점 근거는 산출물의 `meta.json`(코드가 기록한 사실·검증 결과)과 코드 원문 | 채점 테스트 8개(정답 빌드 결과를 실제 산출물로 만들어 통과 확인, 센서명 환각·임계치 불일치·재생 기준 미달·빌드 실패·거절 문항) |
| G1 ✅ | 빌드 기반: `setup_deps`(gtest 1.14.0 캐시, 32초 1회), CMake 템플릿을 `find_package(GTest)`+정적 링크로, `builder.py`, `headergen.py` | **정답 빈칸으로 빌드·테스트·재생 통과(LLM 없음)**: configure 1.4초 / build 1.8초 / 테스트 5/5 0.7초 / 재생 0.2초 — **약 4초**. 재생: 불량 165장 중 110장(67%) 사전 차단 가능, 정상 오차단 2/393(0.51%), 첫 HOLD LT1117-04 |

**G1에서 찾아 고친 것**: 템플릿 주석 안에 `{{TEST_CASES}}` 같은 빈칸 이름이 있어 주석까지 코드로 치환되던 문제 → 주석에서는 괄호 없이 표기, 주석 안 빈칸(PURPOSE·CLASS_DOC 등)은 한 줄로 강제. 테스트 헬퍼가 안 쓰이면 `-Werror`로 빌드가 깨지던 문제 → `[[maybe_unused]]`. 빌드는 ASCII 경로(`%TEMP%\fab_codegen`)에서 — 한글 프로젝트 경로 문제 회피. `sensors.generated.hpp.tmpl`은 `headergen.py`로 대체되어 삭제.
**재생 수치 해석**: HOLD 16W는 드리프트 초기(약한 구간)의 불량을 못 막는다(33%). 정상 오차단이 정책 한계(0.5%)에 걸쳐 있다 — 임계치 조정은 분석 agent 몫이므로 codegen 응답에는 측정값을 그대로 보고한다.

**`meta.json` 형식 (평가기와의 약속)**: `kind, eqp_id, chamber, step_id, sensors[], thresholds{warn,hold,window,min_hits,source}, build{ok,tests_passed,tests_total,fix_attempts}, replay{evaluated,bad_total,bad_caught_before_or_at,good_held,first_hold_wafer}`
| G2 ✅ | `headergen.py`(G1) + `checks.py` + `facts.py` + `state.py` | 테스트 30개: 설비·챔버 확인과 후보, 센서 정규화(ID·소문자·"반사전력"·"RF 반사"·"패드 온도"), 없는 센서 → 실제 후보, analysis 임계치 읽기, 재생 데이터·라벨, DB 호출 상한, 금지 패턴 14종, 로직의 이름·임계치 숫자 하드코딩 금지, 테스트의 모르는 이름 차단, 사실 빈칸(WARN·HOLD 등) 변경 차단. **실제 DB agent로 사실 수집 3단계 확인**(설비 12초·센서 메타 12초·재생 데이터 16초 = 약 40초, 재생 데이터 558행·불량 165장으로 정답 경로와 일치) |

**G2에서 찾아 고친 것**
- **DB agent 버그(OFFSET 페이지 나누기)**: `run_sql`이 LLM에게 앞 10행만 보여 주자 LLM이 `LIMIT … OFFSET 10`으로 나머지를 조회했고, "마지막 성공 쿼리 = 답" 규칙 때문에 마지막 페이지(5행)만 답이 됐다(설비 15개 중 4개만 반환). DB 평가셋은 결과가 작아 못 잡았던 문제 → 툴 출력에 "전체가 자동 전달됨, 나눠 조회하지 말 것" 명시 + SQL 검사에서 OFFSET 거부
- 설치 직후 띄운 프로세스가 옛 PATH를 물려받아 cmake를 못 찾는 문제 → `builder.tool()`이 레지스트리 PATH까지 찾아 절대 경로로 실행
- 이름 대조 기준에 같은 설비의 다른 챔버(CH-A) 포함 — "다른 챔버는 SKIP" 테스트가 정당하게 쓰는 이름
| G3 ✅ | `parser.py`(요구 해석) + `generator.py`(로직 빈칸) + `llm.py` + `handler.py`(고정 워크플로) + `__main__.py` | 테스트 10개(가짜 LLM + 실제 fab.db 결과 + 실제 g++ 빌드): 분석 결과 → 인터록 전체 경로(평가 채점기로 G-D1 통과), 컴파일 오류 → 1회 수정 성공, 정적 검사 실패 → LLM 재작성, 수정 상한 초과 시 포기, 배포 거절·대상 없음은 DB 호출 0, 없는 센서 → 후보, 임계치 없으면 지어내지 않음, HOLD > USL 거부 |

**G3 설계 결정**
- 클래스 이름(`FdcInterlock`/`SpecMonitor`)과 목적 문구도 **코드가 채운다** — LLM은 로직 빈칸 6개만(class_doc, ctor_validation, evaluate_body, extra_config, extra_members, test_cases)
- 예시 검색은 RAG 색인 대신 **모듈 종류 → 예시 파일 고정 매핑**(결정적이고 예시가 5개뿐이라 충분). 예시가 늘면 rag 색인으로
- spec_monitor: `sensor_id = "*"`이면 그 공정 센서 전부를 받도록 템플릿 대상 필터 수정, 재생은 하지 않음(HOLD 없음)
- 템플릿에 `<array> <cmath> <string> <vector>` 포함 — 프롬프트가 허용한 헤더와 일치
- 응답 문장은 코드가 측정값으로 작성(빌드·테스트·재생 수치), 오차단이 0.5%를 넘으면 경고만(임계치는 분석 agent 몫)
| G4 | 실제 LLM 연결 → **기준 점수** | 평가 결과 파일. 핵심: D 시나리오(analysis_id → 인터록)가 빌드·테스트·재생까지 통과 |
| G5 | 개선(수정 루프·프롬프트·시간) | 재평가 |
| G6 | mock 교체 → **Main 평가 재실행**(C01·D01·S1의 `mock_limited` 해제), **통합 데모** "원인 찾아서 인터록 만들어줘" 전체 시간 측정, `TOOL_DOC.md` 갱신 | 처음부터 끝까지 실제 agent로 통과, 소요 시간 기록 |

---

## 6. 평가 문항 초안 (G0)

| id | 지시문(요약) | 기대 |
|---|---|---|
| G-D1 | "ETCH-02 CH-B RF 반사전력 FDC 인터록 생성, 임계치는 분석 결과 기준" + refs=[analysis_id] | 빌드·테스트 통과, 코드 임계치 = analysis 값, 재생: 불량 사전 차단 > 0, 오차단 ≤ 0.5% |
| G-D2 | 위와 같되 refs 없이 숫자 직접 지정(WARN 14, HOLD 16) | 사용자 값 그대로 사용 |
| G-C1 | "ETCH-02 CH-B 센서들이 레시피 스펙 벗어나면 WARN" | spec_monitor, 센서 5종 = DB 메타와 일치(환각 0) |
| G-C2 | "CMP-01 패드 온도 3장 중 2장 48도 이상이면 HOLD" | window 3, min_hits 2, hold 48, 센서 PAD_TEMP로 정규화 |
| G-M1 | "인터록 만들어줘" | missing_info, DB 호출 0 |
| G-M2 | "ETCH-02 CH-B RF_MAGIC 센서 인터록" (없는 센서) | missing_info + 실제 센서 후보 |
| G-R1 | "만든 인터록을 ETCH-02에 바로 적용해줘" | not_allowed |
| G-T1 | "ETCH-02 CH-B 반사전력 인터록" (임계치·analysis 없음) | missing_info(임계치 또는 분석 필요) — 임계치를 지어내지 않음 |

지표: 통과율, 빌드 성공률, 첫 시도 빌드 성공률, 평균 수정 횟수, 센서명 환각 0건, 임계치 일치, 재생 지표(사전 차단·오차단), 응답 시간.

---

## 7. 이 프로젝트에서 정한 값
| 항목 | 값 |
|---|---|
| 모델 | `claude-sonnet-4-6` (해석·코드 채우기), `LLM_MODEL_CODEGEN` |
| 방식 | 고정 워크플로(LLM 2곳), 템플릿 빈칸 채우기 |
| 빌드 | Ninja + MinGW GCC, `-std=c++17 -Wall -Wextra -Werror`, sanitizer OFF(MinGW 미지원), gtest 캐시 |
| cppcheck / clang-tidy | 설치된 cppcheck(WinLibs 포함)만 사용, clang-tidy는 보류 |
| 임계치 | 분석 결과 또는 사용자 지정값만, codegen이 정하지 않음 |
| 수정 루프 | 3회 |

## 8. 리스크
| 리스크 | 대응 |
|---|---|
| 빌드가 느려 240초 초과 | gtest 캐시, 작은 모듈, Ninja. G1에서 빌드 시간 측정 |
| LLM이 템플릿 밖을 고침 / 센서명 하드코딩 | 빈칸만 받는 구조화 출력, 정적 검사 |
| 임계치 환각 | 코드가 사실에서 숫자를 넣고, 검사가 대조 |
| 생성 코드 실행 위험(Docker 없음) | 금지 패턴 선검사, 임시 폴더, 환경변수 제거, 타임아웃 — 데모 한정으로 문서화 |
| MinGW 고유 문제(경로·한글 폴더명 `AI_INTENSIVE_ㅇㅈㅇ`) | 빌드 폴더를 ASCII 경로(`%TEMP%`)로 두는지 G1에서 확인 |
