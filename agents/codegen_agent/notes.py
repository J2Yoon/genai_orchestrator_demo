"""코드 생성 agent의 판단 근거 (U0) — 요구 해석 결과와 실제 데이터로 확인한 사실, 검증 결과에서 코드가 만든다. LLM 없음."""
from contracts.schemas import TraceNote

KIND_NAME = {"fdc_interlock": "FDC 인터록 (센서 하나, WARN/HOLD)", "spec_monitor": "레시피 스펙 감시 (공정 센서 전부, LSL/USL)"}


def build_notes(creq, f, res=None) -> list[TraceNote]:
    notes: list[TraceNote] = [TraceNote(kind="해석", text=f"만들 모듈: {KIND_NAME.get(f.kind, f.kind)}")]
    notes.append(TraceNote(kind="조건", text=f"대상: {f.eqp_id} {f.chamber} · 공정 {f.step_id} (DB 설비 목록에서 확인)"))
    terms = list(getattr(creq, "sensors", None) or [])
    if f.kind == "fdc_interlock" and f.sensors:
        s = f.sensors[0]
        said = f"'{terms[0]}' → " if terms and terms[0] != s.sensor_id else ""
        notes.append(TraceNote(kind="데이터", text=f"센서: {said}{s.sensor_id} ({s.unit}), 레시피 스펙 {s.lsl}~{s.usl} (DB 센서 메타)"))
    elif f.sensors:
        notes.append(TraceNote(kind="데이터", text=f"감시 센서 {len(f.sensors)}종: " + ", ".join(x.sensor_id for x in f.sensors[:6])))
    t = f.thresholds
    if f.kind == "fdc_interlock":
        if t.source.startswith("analysis:"):
            src = f"분석 결과 {f.analysis_id or t.source.split(':', 1)[1]}에서"
        elif t.source == "user":
            src = "요청에 적힌 값"
        else:
            src = t.source or "출처 미상"
        notes.append(TraceNote(kind="출처", text=f"임계치: WARN {t.warn} / HOLD {t.hold} ({t.stat} 기준, 최근 {t.window}장 중 {t.min_hits}장) — {src}"))
    else:
        notes.append(TraceNote(kind="출처", text="판정 기준: 레시피 스펙(LSL/USL) — DB 레시피 표"))
    if res is not None and getattr(res, "ok", False):
        v = f"검증: 빌드 성공, 단위 테스트 {res.tests_passed}/{res.tests_total} 통과"
        if res.replay:
            r = res.replay
            v += f", 과거 데이터 재생 — 불량 {r.get('bad_total')}장 중 {r.get('bad_caught_before_or_at')}장 사전 차단, 정상 {r.get('good_held')}장 오경보"
        notes.append(TraceNote(kind="검증", text=v))
    for n in notes:
        n.agent = "codegen"
    return notes
