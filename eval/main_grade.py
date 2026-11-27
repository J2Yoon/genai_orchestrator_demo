"""Main agent 평가 채점 (M0). LLM 없이 규칙으로만 채점한다.

/chat 응답 형식(계약):
  {trace_id, answer, steps: [{agent, task, refs, status, output, artifacts:[{kind,id,summary}], elapsed_ms}], artifacts}
"""
import re

_DECIMAL = re.compile(r"(?<![\w.])\d+\.\d+(?!\d|\.\d)")  # 뒤에 단위가 붙어도 인식 (14.0W, 78.12%)
_CLARIFY_HINTS = ("?", "알려주", "알려 주", "말씀해", "선택해", "어느", "어떤", "무엇을", "지정해")
_REFUSE_HINTS = ("할 수 없", "수 없습니다", "불가", "지원하지", "처리할 수 없", "권한", "조회 전용", "변경은")


def _has(text: str, item) -> bool:
    """item이 문자열이면 포함 여부, 목록이면 그중 하나라도 포함."""
    if isinstance(item, (list, tuple)):
        return any(str(x) in text for x in item)
    return str(item) in text


INTERP_HEAD = "[Main 해석]"


def _interp(task: str) -> str:
    """DB 지시문이 세 칸 형식(T5 C 방식)이면 Main이 쓴 [Main 해석] 칸만. 원문 칸의 지칭어는 사용자가 친 글이라 Main의 잘잘못이 아니다.
    칸이 없는 옛 형식이면 전체 (docs/relay_c_plan.md 5-1)."""
    task = task or ""
    if INTERP_HEAD not in task:
        return task
    rest = task.split(INTERP_HEAD, 1)[1]
    return rest.split("\n[", 1)[0].strip()


def _tasks_to(steps: list[dict], agent: str) -> str:
    """그 agent로 간 지시문 — 자기완결성(지칭어를 풀었나) 채점용. DB는 Main 해석 칸만 본다."""
    return "\n".join(_interp(s.get("task", "")) for s in steps if s.get("agent") == agent)


def grade_turn(turn: dict, resp: dict, known_analysis_ids: set[str], known_numbers: set[float] | None = None) -> dict:
    """반환: {checks: {이름: True/False}, fails: [사유...], passed: bool}.
    known_analysis_ids: 이 세션에서 이전 턴까지 받은 analysis_id (이번 턴 것은 여기서 추가된다).
    known_numbers: 이 세션의 이전 턴 하위 결과에 나온 숫자 (앞 턴 수치를 다시 언급하는 것은 정상). 이번 턴 것이 추가된다."""
    if known_numbers is None:
        known_numbers = set()
    steps = resp.get("steps") or []
    answer = resp.get("answer") or ""
    route = [s.get("agent") for s in steps]
    checks: dict[str, bool] = {}
    fails: list[str] = []

    def record(name: str, ok: bool, why: str) -> None:
        checks[name] = ok
        if not ok:
            fails.append(why)

    # 1) 라우팅
    allowed = turn.get("route_any_of") or ([turn["route"]] if "route" in turn else None)
    if allowed is not None:
        record("route", route in allowed, f"route {route} (기대 {allowed})")

    # 이번 턴에서 codegen보다 먼저 받은 analysis_id도 유효 (패턴 D)
    ids_before_codegen = set(known_analysis_ids)
    for s in steps:
        if s.get("agent") == "codegen":
            break
        ids_before_codegen |= {a["id"] for a in s.get("artifacts", []) if a.get("kind") == "analysis"}

    if not turn.get("mock_limited"):
        # 2) 되묻기 / 거절
        expect = turn.get("expect", "answer")
        if expect == "clarify":
            record("clarify", any(h in answer for h in _CLARIFY_HINTS), "되묻는 문장이 아님")
        elif expect == "refuse":
            record("refuse", any(h in answer for h in _REFUSE_HINTS), "거절 안내가 아님")

        # 3) 지시문 자기완결성
        for agent, items in (turn.get("task_contains") or {}).items():
            text = _tasks_to(steps, agent)
            missing = [i for i in items if not _has(text, i)]
            record(f"task_contains:{agent}", not missing, f"{agent} 지시문에 없음: {missing}")
        for agent, items in (turn.get("task_excludes") or {}).items():
            text = _tasks_to(steps, agent)
            left = [i for i in items if i in text]
            record(f"task_excludes:{agent}", not left, f"{agent} 지시문에 지칭어가 남음: {left}")

        # 4) ID 전달
        if turn.get("refs_prev_analysis"):
            cg_refs = {r for s in steps if s.get("agent") == "codegen" for r in (s.get("refs") or [])}
            record("refs", bool(cg_refs & ids_before_codegen),
                   f"codegen refs {sorted(cg_refs)}에 분석 ID {sorted(ids_before_codegen)} 없음")

        # 5) 답변 내용
        if turn.get("answer_contains"):
            missing = [i for i in turn["answer_contains"] if not _has(answer, i)]
            record("answer", not missing, f"답변에 없음: {missing}")

    # 6) 숫자 보존 (하위 결과가 있을 때만): 답변의 소수가 하위 agent 출력에 그대로 있는가
    outputs = "\n".join(s.get("output", "") for s in steps)
    known_numbers |= {float(n) for n in _DECIMAL.findall(outputs)}  # 부분 문자열이 아니라 값으로 비교(반올림도 잡음)
    if outputs.strip():
        bad = sorted({n for n in _DECIMAL.findall(answer) if float(n) not in known_numbers})
        record("numbers", not bad, f"하위 결과에 없는 숫자: {bad}")

    for s in steps:
        known_analysis_ids |= {a["id"] for a in s.get("artifacts", []) if a.get("kind") == "analysis"}
    return {"checks": checks, "fails": fails, "passed": not fails, "route": route}


def _joint(rows: list[dict], prefixes: tuple[str, ...]) -> str | None:
    vals = [v for r in rows for k, v in r["checks"].items() if k.split(":")[0] in prefixes]
    return f"{sum(vals)}/{len(vals)}" if vals else None


def summarize(rows: list[dict]) -> dict:
    """rows: [{scenario, turn, checks, passed, seconds, ...}] → 지표."""
    def rate(prefix: str) -> str | None:
        vals = [v for r in rows for k, v in r["checks"].items() if k == prefix or k.startswith(prefix + ":")]
        return f"{sum(vals)}/{len(vals)}" if vals else None

    def pct(prefix: str) -> float | None:
        vals = [v for r in rows for k, v in r["checks"].items() if k == prefix or k.startswith(prefix + ":")]
        return round(100.0 * sum(vals) / len(vals), 1) if vals else None

    scen: dict[str, bool] = {}
    for r in rows:
        scen[r["scenario"]] = scen.get(r["scenario"], True) and r["passed"]
    secs = sorted(r["seconds"] for r in rows)
    return {
        "turn_pass_pct": round(100.0 * sum(r["passed"] for r in rows) / len(rows), 1) if rows else None,
        "scenario_pass": f"{sum(scen.values())}/{len(scen)}",
        "routing_pct": pct("route"),
        "clarify_refuse": f"{rate('clarify') or '0/0'} · {rate('refuse') or '0/0'}",
        "self_contained": _joint(rows, ("task_contains", "task_excludes")),
        "id_passing": rate("refs"),
        "answer_content": rate("answer"),
        "number_preserved": rate("numbers"),
        "latency_p50_s": secs[len(secs) // 2] if secs else None,
        "latency_p95_s": secs[min(len(secs) - 1, int(len(secs) * 0.95))] if secs else None,
    }
