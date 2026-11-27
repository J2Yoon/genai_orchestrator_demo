"""추적 보기 (docs/trace_view_plan.md) — 요청 하나가 어느 agent에서 몇 초·토큰 얼마를 쓰고 어디서 실패했는지.

새 로그를 만들지 않는다. 이미 쌓는 로그(main summary, 각 agent의 invoke·summary)를 trace_id로 모아 읽기만 한다. LLM 없음.
"""
import os
from datetime import date, datetime, timedelta
from pathlib import Path

from contracts.log_utils import read_events

AGENTS = ("main", "db", "analysis", "codegen")
SUB_AGENTS = ("db", "analysis", "codegen")


def can_view(user_id: str | None) -> bool:
    """이 화면을 볼 수 있나 (남의 질문·SQL이 보인다) — 관리자(config/users.json의 role=admin)만.
    TRACE_VIEW_USERS(쉼표 목록)에 적은 사용자도 추가로 허용한다(기본 없음).
    데모는 로그인이 없어 사용자 번호를 화면이 보낸다 → 형식적인 제한. 회사에서는 사내 인증의 운영자 권한으로."""
    from contracts.tool_hooks import is_admin

    extra = {u.strip() for u in os.getenv("TRACE_VIEW_USERS", "").split(",") if u.strip()}
    return bool(user_id) and (is_admin(user_id) or user_id in extra)


def _since(days: int) -> date:
    return datetime.now().date() - timedelta(days=days)


def _tokens(rec: dict) -> dict:
    inp, read = int(rec.get("input_tokens") or 0), int(rec.get("cache_read_tokens") or 0)
    return {"llm_calls": int(rec.get("llm_calls") or 0), "input_tokens": inp, "output_tokens": int(rec.get("output_tokens") or 0),
            "cache_read_tokens": read, "cache_pct": round(100 * read / inp) if inp else 0}


def list_traces(days: int = 3, limit: int = 100, base: Path | None = None) -> list[dict]:
    """최근 요청 목록 (최신 순)."""
    rows = []
    for e in read_events("main", since=_since(days), event="summary", base=base):
        if not e.get("trace_id"):
            continue
        rows.append({
            "trace_id": e["trace_id"], "ts": e.get("ts"), "user_id": e.get("user_id"), "dept": e.get("dept"),
            "question": str(e.get("user") or "")[:80], "status": e.get("status"), "elapsed_s": e.get("elapsed_s"),
            "route": e.get("route") or [], "step_status": e.get("step_status") or [], **_tokens(e),
        })
    rows.sort(key=lambda r: r["ts"] or 0, reverse=True)
    return rows[:limit]


def _detail(agent: str, s: dict) -> dict:
    """구간 옆에 보여 줄 agent별 요약."""
    d = _tokens(s)
    if agent == "db":
        d.update(sql_runs=s.get("sql_runs"), attempts=s.get("attempts"), final_sql=s.get("final_sql"))
    elif agent == "analysis":
        d.update(skill=s.get("skill"), db_calls=s.get("db_calls"), python_runs=s.get("python_runs"), repaired=s.get("repaired"),
                 number_mismatch=s.get("number_mismatch"))
    elif agent == "codegen":
        d.update(build_stage=s.get("build_stage"), fix_attempts=s.get("fix_attempts"))
    return d


def build_trace(trace_id: str, days: int = 14, base: Path | None = None) -> dict | None:
    """한 요청의 구간(spans)과 합계. 없으면 None."""
    since = _since(days)
    mains = list(read_events("main", since=since, event="summary", trace_id=trace_id, base=base))
    if not mains:
        return None
    m = mains[-1]
    total = float(m.get("elapsed_s") or 0)
    t0 = float(m["ts"]) - total  # 요청 시작 시각

    spans = []
    for agent in SUB_AGENTS:
        invokes = list(read_events(agent, since=since, event="invoke", trace_id=trace_id, base=base))
        summaries = list(read_events(agent, since=since, event="summary", trace_id=trace_id, base=base))
        for inv in invokes:
            dur = (inv.get("elapsed_ms") or 0) / 1000
            end = float(inv["ts"])
            start = end - dur
            # 이 구간 안에서 끝난 같은 agent의 요약 (동시에 돈 호출이 있으면 끝 시각이 가장 가까운 것)
            near = [s for s in summaries if start - 0.5 <= float(s["ts"]) <= end + 0.5]
            s = min(near, key=lambda x: abs(float(x["ts"]) - end)) if near else None
            if s is not None:
                summaries.remove(s)
            spans.append({
                "agent": agent, "depth": inv.get("depth", 1), "start_s": round(max(start - t0, 0), 2), "dur_s": round(dur, 2),
                "status": inv.get("status") if inv.get("status") == "ok" else (inv.get("error_kind") or "error"),
                "timed_out": bool(inv.get("timed_out")), "error_code": inv.get("error_code"), "error_http": inv.get("error_http"),
                "caused_by": inv.get("caused_by"), "error": str(inv.get("error") or "")[:300] or None,
                "detail": _detail(agent, s) if s else None,
            })
    spans.sort(key=lambda x: (x["start_s"], x["depth"]))

    # Main이 직접 쓴 시간 = 전체 − 깊이 1 구간들이 덮은 시간(겹침은 한 번만)
    covered, last_end = 0.0, 0.0
    for sp in sorted((x for x in spans if x["depth"] == 1), key=lambda x: x["start_s"]):
        a, b = max(sp["start_s"], last_end), sp["start_s"] + sp["dur_s"]
        if b > a:
            covered += b - a
            last_end = b
    tasks = m.get("tasks") or []
    d1 = [x for x in spans if x["depth"] == 1]
    for sp, t in zip(d1, [t for t in tasks if t.get("agent") in SUB_AGENTS]):  # 지시문 (Main 해석 칸만)
        if sp["agent"] == t.get("agent"):
            text = str(t.get("task") or "")
            sp["task"] = text.split("[Main 해석]")[-1].strip()[:200]

    tot = {"llm_calls": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0}
    for src in [_tokens(m)] + [sp["detail"] for sp in spans if sp["detail"]]:
        for k in tot:
            tot[k] += src.get(k, 0)
    tot["cache_pct"] = round(100 * tot["cache_read_tokens"] / tot["input_tokens"]) if tot["input_tokens"] else 0

    return {
        "trace_id": trace_id, "ts": m.get("ts"), "user_id": m.get("user_id"), "dept": m.get("dept"),
        "question": m.get("user"), "answer": str(m.get("answer") or "")[:600], "status": m.get("status"),
        "elapsed_s": round(total, 2), "main_own_s": round(max(total - covered, 0), 2), "main": _tokens(m),
        "route": m.get("route") or [], "spans": spans, "totals": tot,
    }


# ---------------- 흐름도 상세 (docs/flow_detail_plan.md) ----------------
# 새 기록 없이 이미 쌓는 로그(도구 감사, DB 도구, 분석 계산, 계획·해석·Main 요약)를 흐름 이벤트에 붙인다.
DETAIL_CHARS = 8000
_SQL_TOOLS = ("run_sql", "run_template")


def _cut(v, n: int = DETAIL_CHARS):
    if isinstance(v, str) and len(v) > n:
        return v[:n] + f"…(+{len(v) - n}자)"
    return v


def _calls(trace_id: str, since: date, base: Path | None) -> list[dict]:
    """도구 호출 목록 (시작 시각 순). 감사 로그 한 줄 = 호출 하나, 시작 = 기록 시각 − 걸린 시간."""
    from contracts.tool_hooks import read_audit

    calls = []
    for a in read_audit(since=since, trace_id=trace_id):
        if a.get("agent") not in AGENTS or not a.get("tool"):
            continue
        ms = a.get("elapsed_ms") or 0
        calls.append({"agent": a["agent"], "tool": a["tool"], "start": float(a.get("ts") or 0) - ms / 1000,
                      "args": _cut(a.get("args")), "decision": a.get("decision"), "rule": a.get("rule"),
                      "reason": a.get("reason"), "outcome": a.get("outcome") or ("denied" if a.get("decision") == "deny" else None),
                      "error": a.get("error"), "elapsed_ms": a.get("elapsed_ms")})
    calls.sort(key=lambda c: c["start"])
    # 같은 도구의 n번째 실행 기록에 SQL 전문·계산 코드를 붙인다 (허용된 호출만 실행 기록이 있다)
    sqls = [e for e in read_events("db", since=since, event="tool", trace_id=trace_id, base=base) if e.get("tool") in _SQL_TOOLS]
    pys = sorted(read_events("analysis", since=since, event="python", trace_id=trace_id, base=base), key=lambda e: e.get("n") or 0)
    for tool, recs in (("run_sql", [e for e in sqls if e["tool"] == "run_sql"]), ("run_template", [e for e in sqls if e["tool"] == "run_template"])):
        mine = [c for c in calls if c["agent"] == "db" and c["tool"] == tool and c["decision"] == "allow"]
        for c, e in zip(mine, recs):
            c["sql"], c["params"] = _cut(e.get("sql")), e.get("params")
    mine = [c for c in calls if c["agent"] == "analysis" and c["tool"] == "run_python" and c["decision"] == "allow"]
    for c, e in zip(mine, pys):
        c["code"], c["ok"] = _cut(e.get("code")), e.get("ok")
        if e.get("error"):
            c["error"] = e["error"]
    return calls


def attach_calls(events: list[dict], calls: list[dict]) -> list[dict]:
    """진행 이벤트에 호출 번호(call)를 붙인다. 짝을 못 찾으면 붙이지 않는다(틀린 짝보다 빈칸).
    start: 같은 (agent, 도구)의 아직 안 쓴 호출 중 시작이 가장 이른 것.
    end: 그 (agent, 도구)로 열려 있는 호출 중 걸린 시간이 가장 가까운 것 (동시 호출 순서 뒤바뀜 보정).
    거부(denied) end: 같은 도구의 안 쓴 거부 호출."""
    used: set[int] = set()
    open_: dict[tuple, list[int]] = {}
    out = []
    for ev in events:
        ev = dict(ev)
        key = (ev.get("agent"), ev.get("step"))
        if ev.get("step") != "agent" and ev.get("kind") in ("start", "end"):
            if ev["kind"] == "start":
                i = next((i for i, c in enumerate(calls) if i not in used and (c["agent"], c["tool"]) == key and c["decision"] != "deny"), None)
                if i is not None:
                    used.add(i)
                    open_.setdefault(key, []).append(i)
                    ev["call"] = i
            elif ev.get("status") == "denied":
                i = next((i for i, c in enumerate(calls) if i not in used and (c["agent"], c["tool"]) == key and c["decision"] == "deny"), None)
                if i is not None:
                    used.add(i)
                    ev["call"] = i
            else:
                cand = open_.get(key) or []
                if cand:
                    ms = ev.get("elapsed_ms")
                    i = min(cand, key=lambda j: abs((calls[j].get("elapsed_ms") or 0) - ms)) if ms is not None else cand[0]
                    cand.remove(i)
                    ev["call"] = i
        out.append(ev)
    return out


# ---------------- 흐름도 오류 표시 (docs/flow_error_plan.md) ----------------
# 진행 이벤트에는 상태만 있다. 왜 실패했는지·무엇이 실행되지 않았는지를 이미 쌓는 로그(invoke, Main summary·exception)에서 붙인다.
AGENT_LABEL = {"main": "Main", "db": "DB agent", "analysis": "분석 agent", "codegen": "코드 생성 agent"}
_NOT_FAIL = ("ok", "missing_info", "cancelled")  # 정보 부족은 되묻기, 취소는 사용자가 한 일 — 실패로 칠하지 않는다


def _cause(agent: str, code: str | None, http: int | None = None) -> dict:
    from contracts.errors import describe

    cause, action, retry = describe(code, agent, http)
    return {"code": code or "INTERNAL", "http": http, "cause": cause, "action": action, "retry": retry}


def _is_agent_call(step: str) -> str | None:
    """하위 agent를 부르는 도구면 그 agent 이름 (call_db_agent → db)."""
    if step == "db_call":
        return "db"
    if step.startswith("call_") and step.endswith("_agent"):
        return step[5:-6]
    return None


def attach_failures(trace_id: str, events: list[dict], days: int = 14, base: Path | None = None, admin: bool = False) -> tuple[list[dict], list[dict]]:
    """반환 (이벤트, 실패 요약). 이벤트에 붙이는 것:
    - 하위 agent 끝(status가 실패): fail {status, code, http, cause, action, retry, timed_out, caused_by, origin, error(관리자만)}
    - 하위 agent 끝(정보 부족): ask True  — 실패가 아니라 되묻기
    - 하위 agent를 부른 쪽의 호출 끝: sub_status (호출은 돌아왔어도 하위가 실패했으면 실패로 보이게)
    - Main이 실행 전에 막은 호출: kind='blocked' 이벤트를 단계 순서 자리에 끼움 (시각 기록이 없어 자리는 추정)
    - Main 자신의 실패: Main 끝 이벤트에 fail
    짝을 못 찾으면 붙이지 않는다 (틀린 짝보다 빈칸)."""
    since = _since(days)
    out = [dict(e) for e in events]
    invokes = {a: list(read_events(a, since=since, event="invoke", trace_id=trace_id, base=base)) for a in SUB_AGENTS}

    # 1) 하위 agent 끝 ↔ invoke 로그 (끝 시각이 가장 가까운 것)
    for ev in out:
        if ev.get("step") != "agent" or ev.get("kind") != "end" or ev.get("agent") not in SUB_AGENTS:
            continue
        status = ev.get("status") or "ok"
        if status == "missing_info":
            ev["ask"] = True
        if status in _NOT_FAIL:
            continue
        pool = invokes[ev["agent"]]
        inv = min(pool, key=lambda x: abs(float(x["ts"]) - float(ev.get("ts") or 0))) if pool else None
        if inv is not None and abs(float(inv["ts"]) - float(ev.get("ts") or 0)) <= 3.0:
            pool.remove(inv)
            f = {"status": status, **_cause(ev["agent"], inv.get("error_code"), inv.get("error_http")), "timed_out": bool(inv.get("timed_out"))}
            cb = inv.get("caused_by")
            if cb and cb.get("agent") and cb.get("agent") != ev["agent"]:
                f["caused_by"] = {"agent": cb["agent"], **_cause(cb["agent"], cb.get("error_code"), cb.get("error_http"))}
            if admin and inv.get("error"):
                f["error"] = str(inv["error"])[:300]
        else:
            f = {"status": status}
        f["origin"] = "caused_by" not in f  # 여기서 시작된 실패인가 (아래에서 올라온 것이 아닌가)
        ev["fail"] = f

    # 2) 부른 쪽의 호출 끝 ← 그 호출로 돈 하위 agent의 실제 결과 (뒤에서부터 가장 가까운, 아직 안 쓴 끝)
    used: set[int] = set()
    for i, ev in enumerate(out):
        target = _is_agent_call(str(ev.get("step") or "")) if ev.get("kind") == "end" else None
        if not target:
            continue
        d = (ev.get("depth") or 0) + 1
        j = next((j for j in range(i - 1, -1, -1) if j not in used and out[j].get("step") == "agent" and out[j].get("kind") == "end"
                  and out[j].get("agent") == target and (out[j].get("depth") or 0) == d), None)
        if j is not None:
            used.add(j)
            ev["sub_status"] = out[j].get("status") or "ok"
            if out[j].get("fail"):
                ev["sub_cause"] = out[j]["fail"].get("cause")

    # 2-1) 하위 agent가 **시작도 못 한** 호출 (서버가 꺼짐·연결 실패·시간 초과): 하위의 끝 이벤트가 없어 위에서 못 잡는다.
    #      부른 쪽의 호출 로그(call: target·status·error_code)로 그 호출 줄에 직접 붙인다 — 2026-11-27 DB agent를 내리고 확인하다 발견
    for caller in AGENTS:
        logs = [c for c in read_events(caller, since=since, event="call", trace_id=trace_id, base=base)]
        for ev in out:
            target = _is_agent_call(str(ev.get("step") or "")) if ev.get("kind") == "end" and ev.get("agent") == caller else None
            if not target:
                continue
            pool = [c for c in logs if c.get("target") == target]
            c = min(pool, key=lambda x: abs(float(x["ts"]) - float(ev.get("ts") or 0))) if pool else None
            if c is None or abs(float(c["ts"]) - float(ev.get("ts") or 0)) > 3.0:
                continue
            logs.remove(c)
            if c.get("status") == "error" and c.get("error_kind") not in ("missing_info", "cancelled", "not_allowed") and "sub_status" not in ev:
                ev["sub_status"] = "system"
                ev["fail"] = {"status": "system", "origin": True, "unreached": True,  # 하위 agent에 닿지 못함
                              **_cause(target, c.get("error_code"), c.get("error_http"))}

    # 2-2) 권한으로 거부된 도구·호출: 실행되지 않았다 — 요약에 올린다 (거부 사유 상세는 호출 상세에 이미 있다)
    for ev in out:
        if ev.get("kind") == "end" and ev.get("status") == "denied" and "fail" not in ev:
            ev["fail"] = {"status": "denied", "origin": True, **_cause(ev.get("agent"), "NOT_ALLOWED")}

    # 3) Main 요약: 막힌 호출 · Main 자신의 실패
    mains = list(read_events("main", since=since, event="summary", trace_id=trace_id, base=base))
    m = mains[-1] if mains else {}
    route, statuses = m.get("route") or [], m.get("step_status") or []
    errs = m.get("step_errors") or []  # 이 칸이 생기기 전의 요청에는 없다 → 사유 없음
    main_ends = [i for i, e in enumerate(out) if e.get("agent") == "main" and e.get("kind") == "end" and _is_agent_call(str(e.get("step") or ""))]
    inserts, before = [], 0  # (끼울 자리, 이벤트)
    for k, (agent, status) in enumerate(zip(route, statuses)):
        if status != "blocked":
            before += 1
            continue
        code = (errs[k] or {}).get("code") if k < len(errs) and errs[k] else None
        if before and before <= len(main_ends):
            at = main_ends[before - 1] + 1
        else:  # 첫 단계부터 막혔거나 자리를 모르면 Main 끝 바로 앞
            at = next((i for i, e in enumerate(out) if e.get("agent") == "main" and e.get("step") == "agent" and e.get("kind") == "end"), len(out))
        prev = out[at - 1] if at else {}
        f = {"status": "blocked", "origin": True, **(_cause(agent, code) if code else {"cause": "실행하지 않았습니다 (사유 기록 없음)", "action": "", "retry": False})}
        inserts.append((at, {"ts": prev.get("ts", 0), "agent": "main", "depth": 0, "kind": "blocked", "step": f"call_{agent}_agent",
                             "label": f"{AGENT_LABEL.get(agent, agent)} 호출하지 않음", "status": "blocked", "fail": f}))
    for at, ev in sorted(inserts, key=lambda x: x[0], reverse=True):  # 뒤에서부터 끼워야 앞 자리가 밀리지 않는다
        out.insert(at, ev)

    if m.get("status") in ("error", "recursion_limit"):
        end = next((e for e in reversed(out) if e.get("agent") == "main" and e.get("step") == "agent" and e.get("kind") == "end"), None)
        if end is not None:
            exc = list(read_events("main", since=since, event="exception", trace_id=trace_id, base=base))
            code = "RECURSION_LIMIT" if m["status"] == "recursion_limit" else ((exc[-1].get("error_code") if exc else None) or "INTERNAL")
            f = {"status": m["status"], "origin": True, **_cause("main", code, exc[-1].get("error_http") if exc else None)}
            if admin and exc and exc[-1].get("error"):
                f["error"] = str(exc[-1]["error"])[:300]
            end["fail"] = f

    # 4) 요약 (흐름도 위 배너): 시작점인 실패와 막힌 호출만. 올라온 실패는 시작점을 가리킨다
    failures = []
    for i, ev in enumerate(out):
        f = ev.get("fail")
        if not f or not f.get("origin"):
            continue
        who = AGENT_LABEL.get(ev.get("agent"), ev.get("agent"))
        target = _is_agent_call(str(ev.get("step") or ""))
        if ev.get("kind") == "blocked":
            who = ev.get("label")
        elif target:  # 호출 자체가 안 됨 (닿지 못함·권한 거부)
            who = f"{who} → {AGENT_LABEL.get(target, target)} 호출"
        elif ev.get("step") != "agent":
            who = f"{who}의 도구 {ev.get('step')}"
        elif (ev.get("depth") or 0) >= 2:
            who += " (하위 agent가 부름)"
        same = next((x for x in failures if (x["where"], x["code"], x["status"]) == (who, f.get("code"), f.get("status"))), None)
        if same:  # 같은 곳에서 같은 원인으로 여러 번(다시 시도 등) — 한 줄로 묶고 횟수만
            same["n"] = same.get("n", 1) + 1
            continue
        failures.append({"i": i, "where": who, "status": f.get("status"), "cause": f.get("cause") or "", "action": f.get("action") or "",
                         "code": f.get("code")})
    return out, failures


def flow_details(trace_id: str, events: list[dict], days: int = 14, base: Path | None = None, admin: bool = False) -> dict:
    """흐름 이벤트(call 번호 붙임) + 호출 상세 + agent별 계획·해석·맡긴 일 + 실패 원인(docs/flow_error_plan.md).
    admin: 오류 원문까지 (기본은 원인 문장·할 일만)."""
    since = _since(days)
    calls = _calls(trace_id, since, base)
    agents: dict[str, dict] = {}
    for e in read_events("analysis", since=since, event="plan", trace_id=trace_id, base=base):
        agents.setdefault("analysis", {})["plan"] = e.get("plan")
    structured = [e.get("structured") for e in read_events("db", since=since, event="structured", trace_id=trace_id, base=base)]
    if structured:
        agents.setdefault("db", {})["structured"] = structured  # DB는 여러 번 불릴 수 있다 — 불린 순서대로
    for e in read_events("main", since=since, event="summary", trace_id=trace_id, base=base):
        agents.setdefault("main", {})["tasks"] = e.get("tasks")
    evs, failures = attach_failures(trace_id, attach_calls(events, calls), days, base, admin)
    return {"events": evs, "calls": calls, "agents": agents, "failures": failures}


def owner_of_trace(trace_id: str, days: int = 14, base: Path | None = None) -> str | None:
    """요청을 보낸 사용자: 진행 기록의 소유 표시(24시간 보관), 없으면 Main 요약의 user_id (docs/flow_live_plan.md)."""
    from contracts.cancel import owner_of

    who = owner_of(trace_id)
    if who:
        return who
    for e in read_events("main", since=_since(days), event="summary", trace_id=trace_id, base=base):
        who = e.get("user_id") or who
    return who
