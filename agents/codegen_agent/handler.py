"""코드 생성 agent POST /v1/invoke — 고정 워크플로 (plan.md 2장). 순서는 코드가 정하고 LLM은 ①⑤에서만 쓴다.

① 요구 해석(LLM) → ② 사실 수집(코드·DB) → ③ 센서 헤더(코드) → ④ 예시(코드)
→ ⑤ 로직 빈칸(LLM) → ⑥ 정적 검사 → ⑦ 빌드·테스트 → ⑧ 재생  (⑥~⑧ 실패 시 오류를 붙여 ⑤로, 최대 max_fix회)
→ ⑨ 산출물 저장·응답 (응답의 숫자는 전부 코드가 측정한 값)
"""
import json
import re
import traceback

from agents.codegen_agent import builder, checks, facts as fx, generator, parser
from agents.codegen_agent import state as st
from agents.codegen_agent.headergen import render
from agents.codegen_agent.notes import build_notes
from agents.codegen_agent.settings import get_codegen_settings
from contracts import progress, store
from contracts.log_utils import log_event
from contracts.schemas import AgentRequest, AgentResponse

FALSE_HOLD_LIMIT = 0.005  # fdc_interlock_policy.md: 정상 웨이퍼 오차단 0.5% 이하


def collect_facts(req: parser.CodeRequest, refs: list[str]) -> fx.Facts:
    rc, th, a_sensor, analysis_id = {}, fx.Thresholds(), None, ""
    analysis_refs = [r for r in refs if store.kind_of(r) == "analysis"] if refs else []
    if analysis_refs:
        analysis_id = analysis_refs[0]
        rc, th, a_sensor = fx.from_analysis(analysis_id, None)

    eqp = req.eqp_id or rc.get("eqp_id")
    if not eqp:
        raise fx.FactsError("missing_info", "대상 설비가 필요합니다 (예: ETCH-02 CH-B). 분석 결과 기준이면 analysis_id를 함께 주세요.", ["설비"])
    chamber, step, etype, chambers = fx.equipment(eqp, req.chamber or rc.get("chamber"))
    metas = fx.sensor_meta(step, etype)

    if req.kind == "spec_monitor":
        # '센서들'·'전체'·'모든 센서' 같은 묶음 표현은 공정 센서 전부 (B29)
        terms = [t for t in req.sensors if not re.search(r"센서들|전체|전부|모든|all", t, re.I)]
        sensors = [fx.resolve_sensor(t, metas) for t in terms] if terms else metas
        return fx.Facts("spec_monitor", eqp, chamber, step, etype, sensors, metas,
                        fx.Thresholds(source="recipe_spec"), analysis_id, chambers)

    terms = req.sensors or ([a_sensor] if a_sensor else [])
    if not terms:
        raise fx.FactsError("missing_info", f"어떤 센서로 인터록을 만들지 필요합니다. 센서 후보: {', '.join(m.sensor_id for m in metas)}.", ["센서"])
    if len(terms) > 1:
        raise fx.FactsError("missing_info", f"인터록은 센서 하나씩 만듭니다. 하나를 골라 주세요: {', '.join(terms)}.", ["센서"])
    sensor = fx.resolve_sensor(terms[0], metas)

    # 임계치: 분석 결과(같은 센서) > 사용자 숫자 > 없음(지어내지 않음)
    if th.source.startswith("analysis") and a_sensor == sensor.sensor_id:
        thresholds = th
    elif req.hold is not None or req.warn is not None:
        hold = req.hold if req.hold is not None else req.warn
        warn = req.warn if req.warn is not None else hold
        thresholds = fx.Thresholds(warn, hold, req.window or 3, req.min_hits or 2, req.stat, "user")
    else:
        hint = f" 분석 결과({analysis_id})에는 {sensor.sensor_id}의 임계치가 없습니다." if analysis_id else ""
        raise fx.FactsError("missing_info", "인터록 임계치가 필요합니다. WARN/HOLD 값을 알려 주거나, 분석 agent가 도출한 "
                            f"분석 결과(analysis_id)를 함께 주세요.{hint}", ["임계치"])
    if thresholds.warn > thresholds.hold:
        raise fx.FactsError("missing_info", f"WARN({thresholds.warn})이 HOLD({thresholds.hold})보다 큽니다. 값을 확인해 주세요.", ["임계치"])
    if thresholds.hold > sensor.usl:
        raise fx.FactsError("missing_info", f"HOLD({thresholds.hold})가 레시피 USL({sensor.usl})보다 큽니다. 레시피 인터록이 먼저 걸리는 값입니다.", ["임계치"])
    return fx.Facts("fdc_interlock", eqp, chamber, step, etype, [sensor], metas, thresholds, analysis_id, chambers)


def summary_text(f: fx.Facts, res: builder.BuildResult, aid: str, fixes: int, replay_note: str) -> str:
    t = f.thresholds
    target = f"{f.step_id} / {f.eqp_id} / {f.chamber} / " + ", ".join(f"{s.sensor_id}({s.unit})" for s in f.sensors)
    if f.kind == "fdc_interlock":
        purpose = f"{f.sensors[0].sensor_id} 이상을 조기에 막는 FDC 인터록 (클래스 FdcInterlock)"
        th = (f"WARN {t.warn} / HOLD {t.hold} {f.sensors[0].unit} ({t.stat} 기준, 최근 {t.window}장 중 {t.min_hits}장), "
              f"출처 {t.source}, 레시피 USL {f.sensors[0].usl} 이내")
    else:
        purpose = "레시피 스펙(LSL/USL) 이탈 시 WARN을 내는 센서 감시 모듈 (클래스 SpecMonitor)"
        th = "센서별 레시피 스펙 (DB recipe_spec에서 생성한 sensors.generated.hpp 상수)"
    lines = [f"목적: {purpose}", f"대상: {target}", f"임계치와 출처: {th}", "",
             "검증 결과:",
             f"- 정적 검사(금지 패턴·이름·임계치 대조): 통과",
             f"- 빌드(C++17, -Wall -Wextra -Werror): 통과" + (f" (수정 {fixes}회 후)" if fixes else " (첫 시도)"),
             f"- 단위 테스트: {res.tests_passed}/{res.tests_total} 통과"]
    if res.replay:
        r = res.replay
        good = max(r["evaluated"] - r["bad_total"], 1)
        rate = r["good_held"] / good
        lines.append(f"- 과거 데이터 재생({r['evaluated']}장): 불량 {r['bad_total']}장 중 {r['bad_caught_before_or_at']}장은 첫 HOLD"
                     f"({r['first_hold_wafer'] or '없음'}) 이후라 사전 차단 가능, 정상 웨이퍼 오차단 {r['good_held']}/{good}장({rate:.2%})")
        if rate > FALSE_HOLD_LIMIT:
            lines.append(f"  ⚠ 오차단이 정책 기준(0.5%)을 넘습니다. 임계치 재검토가 필요합니다(임계치는 분석 결과 기준이라 이 agent는 바꾸지 않음).")
    elif replay_note:
        lines.append(f"- 과거 데이터 재생: {replay_note}")
    lines += ["", "가정과 한계:", "- 웨이퍼 단위 센서 요약값 기준 (실시간 트레이스 아님)",
              "- 재생의 불량 라벨은 '제품 기준선 대비 -5%p 이하' (yield_analysis_sop)",
              "- 입력은 ISensorSource(CSV 구현) — 실제 설비 통신 코드는 포함하지 않음", "",
              "적용 전 확인사항: 설비 엔지니어 검토·승인, 시운전. 판정 결과(enum)만 반환하며 실제 Hold 실행은 상위 제어 계층에서 구현. "
              "이 코드는 초안이며 설비에 직접 적용·배포하지 않습니다.", "",
              f"산출물: code {aid} (소스·테스트·재생 결과, 웹의 산출물 화면에서 코드 원문 확인)"]
    return "\n".join(lines)


def handle(req: AgentRequest, parser_model=None, generator_model=None) -> AgentResponse:
    """parser_model / generator_model은 테스트용 주입."""
    cfg = get_codegen_settings()
    with st.codegen_state(req.trace_id) as s:
        resp, stage, facts_obj, res = None, "parse", None, None
        try:
            progress.emit("info", "parse", "요구사항 해석 중")
            creq = parser.parse(req.task, req.input_refs, model=parser_model)
            if creq.kind == "spec_monitor":  # 스펙 감시는 센서를 안 주면 그 공정 센서 전부 — 센서는 부족한 정보가 아니다 (B29)
                creq.missing = [m for m in creq.missing if "sensor" not in m.lower() and "센서" not in m]
            log_event("codegen", "parsed", trace_id=req.trace_id, request=creq.model_dump())
            if creq.request_type in ("deploy", "modify_recipe"):
                what = "설비 적용·배포" if creq.request_type == "deploy" else "레시피·DB 변경"
                resp = AgentResponse.fail(f"{what}은 할 수 없습니다. 이 agent는 코드 초안을 만들고 빌드·테스트·재생으로 검증만 합니다. "
                                          "적용은 설비 엔지니어 승인 후 별도 절차로 진행해야 합니다.", kind="not_allowed")
            elif creq.request_type == "other":
                resp = AgentResponse.fail("설비 코드 생성 요청이 아닙니다.", kind="not_allowed")
            elif creq.missing and not req.input_refs:
                resp = AgentResponse.fail(f"코드를 만들려면 다음이 필요합니다: {', '.join(creq.missing)}. "
                                          "예: 'ETCH-02 CH-B RF 반사전력이 14 이상이면 WARN, 3장 중 2장이 16 이상이면 HOLD'",
                                          kind="missing_info", missing=creq.missing)
            else:
                stage = "facts"
                progress.emit("info", "facts", "실제 설비·센서·임계치 확인 중")
                facts_obj = collect_facts(creq, req.input_refs)
                resp, res = _generate_and_verify(req, facts_obj, cfg, generator_model)
                if resp.status == "ok":  # 판단 근거: 요구 해석·확인한 사실·검증 결과에서 (U0)
                    resp.trace_notes = build_notes(creq, facts_obj, res)
        except fx.FactsError as e:
            resp = AgentResponse.fail(e.message, kind=e.kind, missing=e.missing)
        except Exception as e:  # noqa: BLE001
            log_event("codegen", "exception", trace_id=req.trace_id, stage=stage, tb=traceback.format_exc())
            resp = AgentResponse.fail(f"코드 생성 중 오류({stage}): {type(e).__name__}: {e}")
        log_event("codegen", "summary", trace_id=req.trace_id, status=resp.status, error_kind=resp.error_kind,
                  kind=facts_obj.kind if facts_obj else None, db_calls=s.db_calls, db_tasks=s.db_tasks,
                  fix_attempts=s.fix_attempts, build_stage=res.stage if res else None,
                  replay=res.replay if res else None, llm_calls=s.llm_calls, input_tokens=s.input_tokens,
                  output_tokens=s.output_tokens, elapsed_s=round(s.elapsed(), 1))
        return resp


def _generate_and_verify(req: AgentRequest, f: fx.Facts, cfg, generator_model=None
                         ) -> tuple[AgentResponse, builder.BuildResult | None]:
    s = st.current()
    module = f.kind
    fixed = generator.fixed_slots(f)
    header = render(f.sensors if f.kind == "fdc_interlock" else f.all_sensors, [(f.eqp_id, c) for c in f.all_chambers],
                    f"trace_id={req.trace_id}, step_id={f.step_id}")
    replay, replay_note = None, ""
    if f.kind == "fdc_interlock":
        replay = fx.replay_data(f)
        if replay is None:
            replay_note = "재생용 데이터를 받지 못해 생략"

    errors: list[str] = []
    res: builder.BuildResult | None = None
    work = None
    for attempt in range(cfg.max_fix + 1):
        if s.elapsed() > cfg.request_budget - 40:
            errors.append(f"시간 예산({cfg.request_budget}초) 부족으로 수정을 중단했다.")
            break
        why = ""
        if errors:
            head = errors[-1].split(":", 1)[0]
            why = {"정적 검사 실패": "정적 검사에서 문제 발견", "build 단계 실패": "컴파일 오류", "configure 단계 실패": "빌드 준비 오류",
                   "test 단계 실패": "단위 테스트 실패", "replay 단계 실패": "재생 검증 실패"}.get(head, head[:40])
        progress.emit("info", "generate", "코드 작성 중" if attempt == 0 else f"오류를 고쳐 다시 작성 중 ({attempt}회차)", why)
        logic = generator.generate(f, errors, header=header, model=generator_model)
        slots = {**fixed, **generator.to_slots(logic)}
        work = builder.new_work_dir(f"{req.trace_id}-{attempt}")
        files = builder.assemble(work, module, slots, header)
        own_files = {k: v for k, v in files.items() if not k.startswith("include/") or k == f"include/{module}.hpp"}
        progress.emit("info", "check", "안전 규칙·이름 정적 검사 중")
        chk = checks.check(slots, own_files, f.names(), fixed)
        if not chk.ok:
            errors.append("정적 검사 실패:\n" + chk.text())
            s.fix_attempts = attempt + 1
            log_event("codegen", "check_failed", trace_id=req.trace_id, attempt=attempt, problems=chk.problems)
            continue
        if replay is not None:
            builder.write_replay_data(work, *replay)
        res = builder.build_and_test(work, module, with_replay=replay is not None)
        log_event("codegen", "build", trace_id=req.trace_id, attempt=attempt, ok=res.ok, stage=res.stage,
                  seconds={x.name: x.seconds for x in res.steps})
        if res.ok:
            break
        if res.stage == "denied":  # 권한 문제는 코드를 고쳐도 안 풀린다 → LLM 수정 루프로 보내지 않음
            raise fx.FactsError("not_allowed", res.error_text())
        errors.append(f"{res.stage} 단계 실패:\n{res.error_text(2500)}")
        s.fix_attempts = attempt + 1

    if res is None or not res.ok:
        last = errors[-1] if errors else "알 수 없는 실패"
        return AgentResponse.fail(f"코드를 {s.fix_attempts}회 고쳤지만 검증을 통과하지 못했습니다. 마지막 오류: {last[:1500]}"), res

    aid, tmp = store.new_artifact_dir(req.trace_id)
    for rel, text in builder.collect_sources(work).items():
        p = tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    t = f.thresholds
    meta = {"kind": f.kind, "eqp_id": f.eqp_id, "chamber": f.chamber, "step_id": f.step_id,
            "sensors": [x.sensor_id for x in f.sensors],
            "thresholds": {"warn": t.warn, "hold": t.hold, "window": t.window, "min_hits": t.min_hits, "stat": t.stat,
                           "source": t.source},
            "build": {"ok": res.ok, "tests_passed": res.tests_passed, "tests_total": res.tests_total,
                      "fix_attempts": s.fix_attempts, "seconds": {x.name: x.seconds for x in res.steps}},
            "replay": res.replay, "analysis_id": f.analysis_id}
    (tmp / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    (tmp / "test_report.txt").write_text(next((x.output for x in res.steps if x.name == "test"), ""), encoding="utf-8")
    store.commit_artifact(aid, tmp)
    title = "FdcInterlock" if f.kind == "fdc_interlock" else "SpecMonitor"
    return AgentResponse.ok(summary_text(f, res, aid, s.fix_attempts, replay_note),
                            artifacts=[store.make_artifact("code", aid, f"{title} C++17 모듈 + gtest"
                                                           + (" + replay" if res.replay else ""))]), res
