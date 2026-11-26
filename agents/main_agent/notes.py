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
            add({"kind": n["kind"], "text": n["text"], "agent": n.get("agent") or step["agent"]})
    return out
