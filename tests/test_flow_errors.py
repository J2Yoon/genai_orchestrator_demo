"""흐름도 오류 표시 (LLM 없음) — docs/flow_error_plan.md. 가짜 로그와 가짜 진행 이벤트로."""
import json
import time

from contracts import trace_view as tv
from contracts.log_utils import daily_path

T0 = time.time() - 600


def write(agent, event, ts, **fields):
    p = daily_path(agent)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": ts, "agent": agent, "event": event, **fields}, ensure_ascii=False) + "\n")


def ev(seq, t, agent, depth, kind, step, status="", label=""):
    return {"seq": seq, "ts": T0 + t, "agent": agent, "depth": depth, "kind": kind, "step": step, "status": status, "label": label}


def main_summary(trace, route, statuses, status="ok", **extra):
    write("main", "summary", T0 + 100, trace_id=trace, status=status, user="q", user_id="proc01", route=route, step_status=statuses,
          tasks=[{"agent": a, "task": f"{a} 일", "refs": []} for a in route], elapsed_s=100.0, **extra)


def test_failure_cause_and_origin(tmp_shared):
    """분석이 DB 때문에 실패: DB 칸이 시작점, 분석 칸은 올라온 실패. Main의 호출 줄은 하위 결과로."""
    tr = "tr-00000000f1"
    write("db", "invoke", T0 + 40, trace_id=tr, depth=2, elapsed_ms=30000, status="error", error_kind="system", error_code="DB_TIMEOUT", error="timeout: SELECT …")
    write("analysis", "invoke", T0 + 45, trace_id=tr, depth=1, elapsed_ms=40000, status="error", error_kind="system",
          error_code="DB_TIMEOUT", caused_by={"agent": "db", "error_code": "DB_TIMEOUT"}, error="분석 실패")
    main_summary(tr, ["analysis"], ["system"])
    events = [ev(1, 0, "main", 0, "start", "agent"), ev(2, 4, "main", 0, "start", "call_analysis_agent"),
              ev(3, 5, "analysis", 1, "start", "agent"), ev(4, 9, "analysis", 1, "start", "call_db_agent"),
              ev(5, 10, "db", 2, "start", "agent"), ev(6, 40, "db", 2, "end", "agent", "system"),
              ev(7, 40.1, "analysis", 1, "end", "call_db_agent", "ok"), ev(8, 45, "analysis", 1, "end", "agent", "system"),
              ev(9, 45.1, "main", 0, "end", "call_analysis_agent", "ok"), ev(10, 100, "main", 0, "end", "agent", "ok")]
    out, failures = tv.attach_failures(tr, events)
    db, an = out[5]["fail"], out[7]["fail"]
    assert db["code"] == "DB_TIMEOUT" and db["origin"] is True and "제한 시간" in db["cause"] and db["action"]
    assert an["origin"] is False and an["caused_by"]["agent"] == "db" and an["caused_by"]["code"] == "DB_TIMEOUT"
    assert out[6]["sub_status"] == "system" and out[8]["sub_status"] == "system" and out[8]["sub_cause"] == an["cause"]  # 호출은 ok로 기록돼도 실제 결과
    assert [(f["i"], f["code"]) for f in failures] == [(5, "DB_TIMEOUT")] and "하위 agent가 부름" in failures[0]["where"]  # 배너는 시작점만
    assert "error" not in db  # 오류 원문은 관리자만
    assert tv.attach_failures(tr, events, admin=True)[0][5]["fail"]["error"].startswith("timeout")


def test_missing_info_is_ask_not_failure_and_parallel_calls(tmp_shared):
    """동시 DB 호출 2건 중 1건만 정보 부족 (B46 모양): 실패가 아니라 되묻기, 어느 호출인지 줄로 구분."""
    tr = "tr-00000000f2"
    main_summary(tr, ["db", "db"], ["ok", "missing_info"])
    events = [ev(1, 0, "main", 0, "start", "agent"), ev(2, 3, "main", 0, "start", "call_db_agent"), ev(3, 3, "main", 0, "start", "call_db_agent"),
              ev(4, 3.1, "db", 1, "start", "agent"), ev(5, 3.1, "db", 1, "start", "agent"),
              ev(6, 9, "db", 1, "end", "agent", "missing_info"), ev(7, 9.1, "main", 0, "end", "call_db_agent", "ok"),
              ev(8, 16, "db", 1, "end", "agent", "ok"), ev(9, 16.1, "main", 0, "end", "call_db_agent", "ok"),
              ev(10, 20, "main", 0, "end", "agent", "ok")]
    out, failures = tv.attach_failures(tr, events)
    assert out[5].get("ask") is True and "fail" not in out[5] and failures == []
    assert out[6]["sub_status"] == "missing_info" and out[8]["sub_status"] == "ok"  # 각 호출 줄이 제 결과를 가리킨다
    assert all("fail" not in e and "ask" not in e for e in (out[7], out[9]))


def test_blocked_call_is_inserted_with_reason(tmp_shared):
    tr = "tr-00000000f3"
    write("analysis", "invoke", T0 + 60, trace_id=tr, depth=1, elapsed_ms=50000, status="ok")
    main_summary(tr, ["analysis", "codegen"], ["ok", "blocked"], step_errors=[None, {"code": "BUDGET"}])
    events = [ev(1, 0, "main", 0, "start", "agent"), ev(2, 9, "main", 0, "start", "call_analysis_agent"), ev(3, 10, "analysis", 1, "start", "agent"),
              ev(4, 60, "analysis", 1, "end", "agent", "ok"), ev(5, 60.1, "main", 0, "end", "call_analysis_agent", "ok"),
              ev(6, 100, "main", 0, "end", "agent", "ok")]
    out, failures = tv.attach_failures(tr, events)
    b = out[5]
    assert len(out) == 7 and b["kind"] == "blocked" and b["step"] == "call_codegen_agent" and b["label"] == "코드 생성 agent 호출하지 않음"
    assert b["fail"]["code"] == "BUDGET" and "시간 예산" in b["fail"]["cause"] and b["ts"] == out[4]["ts"]  # 앞 호출 끝 바로 뒤
    assert out[6]["step"] == "agent" and failures == [{"i": 5, "where": "코드 생성 agent 호출하지 않음", "status": "blocked",
                                                       "cause": b["fail"]["cause"], "action": b["fail"]["action"], "code": "BUDGET"}]


def test_blocked_without_recorded_reason_and_first_step(tmp_shared):
    tr = "tr-00000000f4"  # step_errors가 없는 옛 로그 + 첫 단계부터 막힘
    main_summary(tr, ["db"], ["blocked"])
    events = [ev(1, 0, "main", 0, "start", "agent"), ev(2, 5, "main", 0, "end", "agent", "ok")]
    out, failures = tv.attach_failures(tr, events)
    assert [e["kind"] for e in out] == ["start", "blocked", "end"] and "사유 기록 없음" in out[1]["fail"]["cause"] and len(failures) == 1


def test_main_own_failure(tmp_shared):
    tr = "tr-00000000f5"
    write("main", "exception", T0 + 5, trace_id=tr, error="RateLimitError: 429", error_code="LLM_RATE_LIMIT", error_http=429)
    main_summary(tr, [], [], status="error")
    out, failures = tv.attach_failures(tr, [ev(1, 0, "main", 0, "start", "agent"), ev(2, 5, "main", 0, "end", "agent", "error")])
    assert out[1]["fail"]["code"] == "LLM_RATE_LIMIT" and out[1]["fail"]["http"] == 429 and failures[0]["where"] == "Main"
    tr2 = "tr-00000000f6"
    main_summary(tr2, [], [], status="recursion_limit")
    out, _ = tv.attach_failures(tr2, [ev(1, 0, "main", 0, "end", "agent", "recursion_limit")])
    assert out[0]["fail"]["code"] == "RECURSION_LIMIT"


def test_success_is_untouched_and_unmatched_gets_no_cause(tmp_shared):
    tr = "tr-00000000f7"
    write("db", "invoke", T0 + 9, trace_id=tr, depth=1, elapsed_ms=5000, status="ok")
    main_summary(tr, ["db"], ["ok"])
    events = [ev(1, 0, "main", 0, "start", "agent"), ev(2, 3, "main", 0, "start", "call_db_agent"), ev(3, 4, "db", 1, "start", "agent"),
              ev(4, 9, "db", 1, "end", "agent", "ok"), ev(5, 9.1, "main", 0, "end", "call_db_agent", "ok"), ev(6, 12, "main", 0, "end", "agent", "ok")]
    out, failures = tv.attach_failures(tr, events)
    assert failures == [] and [{k: v for k, v in e.items() if k != "sub_status"} for e in out] == events and out[4]["sub_status"] == "ok"
    # invoke 로그가 없는 실패: 지어내지 않고 상태만
    out, failures = tv.attach_failures("tr-00000000f8", [ev(1, 9, "db", 1, "end", "agent", "system")])
    assert out[0]["fail"] == {"status": "system", "origin": True} and failures[0]["cause"] == ""


def test_unreached_sub_agent_and_denied_call(tmp_shared):
    """하위 agent가 시작도 못 함(서버 꺼짐): 하위의 끝 이벤트가 없다 → 부른 쪽의 호출 로그로 그 호출 줄에 붙인다.
    2026-11-27 DB agent를 내리고 실제로 확인하다 발견 — 붙이기 전에는 흐름도에 실패가 전혀 안 나왔다."""
    tr = "tr-00000000fa"
    write("main", "call", T0 + 4.4, trace_id=tr, target="db", status="error", error_kind="system", error_code="AGENT_DOWN", elapsed_ms=1400)
    main_summary(tr, ["db"], ["system"], step_errors=[{"code": "AGENT_DOWN"}])
    events = [ev(1, 0, "main", 0, "start", "agent"), ev(2, 3, "main", 0, "start", "call_db_agent"),
              ev(3, 4.5, "main", 0, "end", "call_db_agent", "ok"), ev(4, 9, "main", 0, "end", "agent", "ok")]
    out, failures = tv.attach_failures(tr, events)
    f = out[2]["fail"]
    assert f["code"] == "AGENT_DOWN" and f["unreached"] is True and "연결하지 못했습니다" in f["cause"] and out[2]["sub_status"] == "system"
    assert failures[0]["where"] == "Main → DB agent 호출" and failures[0]["i"] == 2

    # 분석 안에서 DB에 닿지 못한 경우도 같은 방식 (분석의 호출 로그)
    tr2 = "tr-00000000fb"
    write("analysis", "call", T0 + 20, trace_id=tr2, target="db", status="error", error_kind="system", error_code="AGENT_TIMEOUT", elapsed_ms=5000)
    main_summary(tr2, ["analysis"], ["ok"])
    out, failures = tv.attach_failures(tr2, [ev(1, 15, "analysis", 1, "start", "call_db_agent"), ev(2, 20.1, "analysis", 1, "end", "call_db_agent", "ok")])
    assert out[1]["fail"]["code"] == "AGENT_TIMEOUT" and failures[0]["where"] == "분석 agent → DB agent 호출"

    # 같은 곳·같은 원인이 여러 번이면 요약은 한 줄 + 횟수
    tr5 = "tr-00000000fe"
    for t in (20, 30):
        write("analysis", "call", T0 + t, trace_id=tr5, target="db", status="error", error_kind="system", error_code="AGENT_DOWN")
    main_summary(tr5, ["analysis"], ["ok"])
    out, failures = tv.attach_failures(tr5, [ev(1, 20.1, "analysis", 1, "end", "call_db_agent", "ok"), ev(2, 30.1, "analysis", 1, "end", "call_db_agent", "ok")])
    assert len(failures) == 1 and failures[0]["n"] == 2 and failures[0]["i"] == 0 and all(e.get("fail") for e in out)

    # 정보 부족으로 돌아온 호출은 호출 로그가 error여도 실패로 만들지 않는다
    tr3 = "tr-00000000fc"
    write("main", "call", T0 + 9, trace_id=tr3, target="db", status="error", error_kind="missing_info")
    main_summary(tr3, ["db"], ["missing_info"])
    out, failures = tv.attach_failures(tr3, [ev(1, 3, "main", 0, "start", "call_db_agent"), ev(2, 9, "main", 0, "end", "call_db_agent", "ok")])
    assert "fail" not in out[1] and failures == []

    # 권한으로 거부된 호출
    tr4 = "tr-00000000fd"
    main_summary(tr4, [], [])
    out, failures = tv.attach_failures(tr4, [ev(1, 2, "main", 0, "end", "call_analysis_agent", "denied"), ev(2, 3, "db", 1, "end", "run_sql", "denied")])
    assert out[0]["fail"]["code"] == "NOT_ALLOWED" and "권한" in out[0]["fail"]["cause"]
    assert [f["where"] for f in failures] == ["Main → 분석 agent 호출", "DB agent의 도구 run_sql"]


def test_flow_details_carries_failures(tmp_shared):
    tr = "tr-00000000f9"
    main_summary(tr, ["db"], ["blocked"], step_errors=[{"code": "CALL_LIMIT"}])
    d = tv.flow_details(tr, [ev(1, 0, "main", 0, "start", "agent"), ev(2, 5, "main", 0, "end", "agent", "ok")])
    assert d["failures"][0]["code"] == "CALL_LIMIT" and d["events"][1]["kind"] == "blocked" and "calls" in d and "agents" in d
