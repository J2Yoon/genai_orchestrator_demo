"""Main의 '어떻게 찾았나' (U0) — 하위 agent 호출 기록(실제로 보낸 지시문, 받은 판단 근거)을 모은다. LLM 없음.

- 전달: Main이 사용자 말을 어떻게 풀어 하위 agent에 보냈나 (지시문 원문 — 상대 날짜가 실제 날짜로 바뀐 것 등이 보인다)
- 그 뒤에 그 호출이 돌려준 근거(해석·조건·데이터·방법·출처·가정·검증)를 종류 순서대로
- 같은 문장은 한 번만. 실패한 호출은 '전달'만 남기지 않는다(근거가 아니므로)
"""
from contracts.progress import AGENT_NAME
from contracts.schemas import NOTE_ORDER

MAX_TASK = 140


def collect(steps: list[dict]) -> list[dict]:
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(n: dict) -> None:
        key = (n["kind"], n["text"])
        if key not in seen:
            seen.add(key)
            out.append(n)

    for step in steps:
        if step.get("status") != "ok":
            continue
        task = " ".join(str(step.get("task", "")).split())
        if len(task) > MAX_TASK:
            task = task[:MAX_TASK] + "…"
        add({"kind": "전달", "text": f"{AGENT_NAME.get(step['agent'], step['agent'])}에 보낸 요청: {task}", "agent": "main"})
        order = {k: i for i, k in enumerate(NOTE_ORDER)}
        # 부른 agent 자신의 근거를 먼저(예: 분석의 질문·방법), 그 agent가 이어받은 하위 근거(예: DB 조건)는 뒤에
        notes = sorted(step.get("notes") or [],
                       key=lambda x: ((x.get("agent") or step["agent"]) != step["agent"], order.get(x.get("kind"), 99)))
        for n in notes:
            if n["kind"] == "시점":  # 답 머리의 '데이터 기준 시점' 줄로 따로 보인다 (T1)
                continue
            add({"kind": n["kind"], "text": n["text"], "agent": n.get("agent") or step["agent"]})
    return out


# ---------------- 답 머리 (T1, docs/answer_header_plan.md) — 실행 기록에서 코드로. LLM 없음 ----------------
MAX_LIMITS = 5
_STEP_NAME = {"db": "데이터 조회", "analysis": "분석", "codegen": "코드 생성"}


def _failure_text(step: dict) -> str | None:
    name = _STEP_NAME.get(step["agent"], step["agent"])
    status, output = step.get("status"), str(step.get("output", ""))
    if status in ("ok", "missing_info", "cancelled"):  # 되묻기·취소는 답 자체가 그 안내다
        return None
    if status == "not_allowed":
        return f"{name}: 부서 권한이 없어 하지 못했습니다"
    if "시간 초과" in output or "시간 예산" in output:
        return f"{name}: 시간 안에 끝나지 않아 중단했습니다 — 기간·대상을 좁히면 됩니다"
    if status == "blocked":
        return f"{name}: 이번 요청의 처리 한도에 걸려 하지 못했습니다"
    return f"{name}: 오류로 끝나지 못했습니다"


def limits(steps: list[dict]) -> list[dict]:
    """⚠ 확인할 점 — 못 한 단계 + 하위 agent가 적용한 가정. [{kind: '못 함'|'가정', text}]"""
    out: list[dict] = []
    seen: set[str] = set()

    def add(kind: str, text: str) -> None:
        if text not in seen and len(out) < MAX_LIMITS:
            seen.add(text)
            out.append({"kind": kind, "text": text})

    for i, step in enumerate(steps):
        text = _failure_text(step)
        if text and not any(s["agent"] == step["agent"] and s.get("status") == "ok" for s in steps[i + 1:]):
            add("못 함", text)  # 같은 agent를 다시 불러 성공했으면 사용자에게는 결과가 있으므로 뺀다
    for step in steps:
        if step.get("status") == "ok":
            for n in step.get("notes") or []:
                if n.get("kind") == "가정":
                    add("가정", n["text"])
    return out


def freshness(steps: list[dict], today: str) -> dict | None:
    """🕒 기준일 + 실제로 읽은 데이터의 반영 시각. 데이터를 본 단계가 없으면 None (인사·거절·되묻기)."""
    used = [s for s in steps if s.get("status") == "ok" and s["agent"] in ("db", "analysis")]
    if not used:
        return None
    parts: list[str] = []
    for s in used:
        for n in s.get("notes") or []:
            if n.get("kind") == "시점":
                for p in str(n["text"]).removeprefix("데이터 반영:").split("·"):
                    p = p.strip()
                    if p and p not in parts:
                        parts.append(p)
    return {"today": today, "data": " · ".join(parts)}
