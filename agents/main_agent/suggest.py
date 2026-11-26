"""다음 질문 추천 (U3) — 이번 턴의 결과(어느 agent가 답했나, 산출물, 분석 판정, 적용한 가정)에서 규칙으로 고른다. LLM 없음.

버튼 종류 (화면과의 약속):
- send: 누르면 그 문장을 바로 보낸다
- fill: 입력창에 문장을 채워 두고 사용자가 고쳐서 보낸다 (가정 바로잡기처럼 값을 사용자가 정해야 할 때)
- open: 산출물을 연다 (코드 파일 보기 등)
부서 권한으로 쓸 수 없는 agent가 필요한 추천은 빼고 보여 준다 (눌러 보고 거절당하지 않게).
"""
import re

from contracts import store
from contracts.tool_hooks import authorize

MAX_SUGGESTIONS = 4


def _allowed(user, agent: str) -> bool:
    return authorize("main", f"call_{agent}_agent", {}, user).allowed


def _analysis(steps: list[dict]):
    """이번 턴에서 성공한 분석의 기록 (가장 마지막)."""
    for step in reversed(steps):
        if step.get("agent") != "analysis" or step.get("status") != "ok":
            continue
        for a in reversed(step.get("artifacts") or []):
            if a.get("kind") == "analysis":
                try:
                    return store.load_analysis(a["id"])
                except store.StoreError:
                    return None
    return None


_SENSOR = re.compile(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]*(PWR|TEMP|PRESS|FLOW|RATE|VOLT|CURR|POS)\b")


def _sensor_in(text: str | None) -> str | None:
    """원인 근거 문장에 나온 센서 ID (예: 'RF_REFL_PWR 급등' → RF_REFL_PWR). 없으면 None."""
    m = _SENSOR.search(text or "")
    return m.group(0) if m else None


_STEP_NAME = {"db": "데이터 조회", "analysis": "분석", "codegen": "코드 생성"}


def build(message: str, steps: list[dict], notes: list[dict], user=None, limits: list[dict] | None = None) -> list[dict]:
    out: list[dict] = []

    def add(label: str, prompt: str = "", kind: str = "send", needs: str | None = None, artifact: str | None = None):
        if needs and not _allowed(user, needs):
            return
        if any(s["label"] == label for s in out):
            return
        item = {"label": label, "kind": kind}
        if prompt:
            item["prompt"] = prompt
        if artifact:
            item["artifact"] = artifact
        out.append(item)

    # 0) 실패한 단계 → 다시 시도 (앞에서 성공한 결과는 이어받게) / 다시 해도 같은 실패면 할 일을 입력창에 (T4)
    for lim in limits or []:
        if lim.get("kind") != "못 함":
            continue
        if lim.get("code") == "STALE_MEMORY":  # 오래된 기억으로 답함 → 새로 조회 (T6)
            add("최신 데이터로 다시 조회", f"{message} — 앞서 조회한 결과 말고 최신 데이터로 다시 조회해줘")
            continue
        if lim.get("agent") == "main" and lim.get("retry"):  # Main 자신이 실패 (LLM 혼잡 등) → 같은 질문 다시
            add("같은 질문 다시 보내기", message)
            continue
        if lim.get("agent") not in _STEP_NAME:
            continue
        name = _STEP_NAME[lim["agent"]]
        if lim.get("retry"):
            add(f"{name} 다시 시도", f"{message} — 실패한 {name} 단계부터 다시 해줘. 앞에서 성공한 결과(산출물 ID)는 그대로 이어서 써줘",
                needs=lim["agent"])
        elif lim.get("code") == "DB_SCOPE":
            add("대상·기간 지정해서 다시", f"{message} (설비: , 기간: )", kind="fill")

    ok = {s["agent"] for s in steps if s.get("status") == "ok"}
    rec = _analysis(steps)

    # 1) 분석이 원인을 찾았으면 → 그 원인을 막는 인터록 (기준값이 있으면 코드, 없으면 기준값 분석부터), 원인 챔버의 센서 추이
    if rec is not None and rec.root_cause and rec.verdict == "cause_found":
        rc = rec.root_cause
        sensor = rec.thresholds[0].sensor if rec.thresholds else _sensor_in(rc.evidence)
        if sensor:  # 분석이 'RF_REFL_PWR_mean'처럼 통계 이름을 붙여 기록하는 경우가 있다 (B39) — 센서 ID만
            sensor = re.sub(r"_(mean|max|min|std|avg)$", "", sensor, flags=re.I)
        if rec.thresholds:  # 인터록 기준값(센서·WARN/HOLD)까지 나온 분석 → 바로 코드
            add("이 원인을 막는 인터록 코드 만들기",
                f"방금 분석 결과({rec.analysis_id})로 {rc.eqp_id} {rc.chamber} FDC 인터록 C++ 코드 만들어줘", needs="codegen")
        else:  # 원인만 찾은 분석 → 코드 생성이 센서·임계치를 되물으므로 기준값 분석을 먼저 권한다
            what = f"{sensor} " if sensor else "원인 센서의 "
            add("인터록 기준값부터 분석하기",
                f"{rc.eqp_id} {rc.chamber} {what}FDC 인터록 WARN/HOLD 기준값을 분석해줘 (원인 분석 {rec.analysis_id} 참고)",
                needs="analysis")
        if sensor:
            add(f"{rc.eqp_id} {rc.chamber} {sensor} 일별 추이 보기",
                f"{rc.eqp_id} {rc.chamber} {sensor} 평균을 {rec.period.from_} ~ {rec.period.to} 일별로 보여줘", needs="db")
        add("같은 기간 결함 유형 보기",
            f"{rec.period.from_} ~ {rec.period.to} {rc.eqp_id} {rc.chamber} 통과 웨이퍼의 결함 유형별 개수 보여줘", needs="db")
    elif rec is not None and rec.verdict in ("no_effect", "inconclusive"):
        add("범위를 넓혀 다시 분석", f"{message} — 기간을 2주로 넓혀서 다시 분석해줘", needs="analysis")

    # 2) 조회만 했으면 → 그 결과의 원인 분석
    if "db" in ok and "analysis" not in ok and "codegen" not in ok:
        add("이 결과의 원인 분석하기", f"방금 조회한 내용({message})에서 수율이 낮은 원인을 분석해줘", needs="analysis")

    # 3) 코드를 만들었으면 → 코드 파일 열기
    for step in steps:
        if step.get("agent") == "codegen" and step.get("status") == "ok":
            for a in step.get("artifacts") or []:
                if a.get("kind") == "code":
                    add("생성된 코드 파일 보기", kind="open", artifact=a["id"])

    # 4) 적용한 가정이 있으면 → 바로잡기 (입력창에 채워 사용자가 고친다)
    for n in notes:
        if n.get("kind") == "가정" and len(out) < MAX_SUGGESTIONS:
            text = n["text"].strip()
            add(f"가정 바꾸기: {text[:24]}{'…' if len(text) > 24 else ''}",
                f"'{text}' 말고 ", kind="fill")

    return out[:MAX_SUGGESTIONS]
