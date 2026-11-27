"""Main agent 서버 (:3700). 사용자(웹)와 만나는 유일한 지점.

POST /chat {message, session_id} → {trace_id, answer, steps, artifacts}   (web/app.py ChatOut과 같은 형식)
GET  /health
main은 /v1/invoke를 제공하지 않는다 — 아무도 main을 호출하지 않는다(역방향 금지).
"""
import os
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

from fastapi import FastAPI
from langgraph.errors import GraphRecursionError
from pydantic import BaseModel

from agents.main_agent import answer_check as ac
from agents.main_agent import memory_answer as mem
from agents.main_agent import state as st
from agents.main_agent.agent import get_agent, get_stateless_agent
from agents.main_agent.memory_repair import is_dangling_error
from agents.main_agent.memory_repair import repair as repair_memory
from agents.main_agent.agent import today
from agents.main_agent.notes import collect as collect_notes
from agents.main_agent.notes import freshness as answer_freshness
from agents.main_agent.notes import limits as answer_limits
from agents.main_agent.suggest import build as build_suggestions
from agents.main_agent.session import claim as claim_session
from agents.main_agent.session import get_session, save_session
from agents.main_agent.settings import get_main_settings
from contracts import cancel, progress, qa_store, results
from contracts.context import new_trace_id, request_context
from contracts.errors import classify_exception
from contracts.errors import describe as describe_error
from contracts.log_utils import log_event
from contracts import compat
from contracts.schemas import CONTRACT_VERSION, UserInfo
from contracts.tool_hooks import resolve_user


class ChatIn(BaseModel):
    message: str
    session_id: str | None = None
    user_id: str | None = None  # 부서는 서버가 config/users.json에서 찾는다
    trace_id: str | None = None  # 화면이 미리 만든 요청 번호 — 진행 상태를 답이 오기 전에 조회하려고 (형식 검사)


def _final_text(messages: list) -> str:
    for m in reversed(messages):
        if getattr(m, "type", "") != "ai":
            continue
        c = m.content
        if isinstance(c, str):
            if c.strip():
                return c.strip()
            continue
        text = "\n".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text").strip()
        if text:
            return text
    return ""


def _usage(messages: list, since: int) -> tuple[int, int, int]:
    calls = inp = out = 0
    for m in messages[since:]:
        if getattr(m, "type", "") == "ai":
            calls += 1
            u = getattr(m, "usage_metadata", None) or {}
            inp += u.get("input_tokens", 0)
            out += u.get("output_tokens", 0)
    return calls, inp, out


QA_ANSWER_CHARS = 4000  # qa 모드에서 지난 답을 대화로 넣을 때 한 답의 최대 길이


def _qa(fn, *args, **kwargs):
    """질의응답 기록 DB 쓰기·읽기 — 실패해도 답은 나간다(로그만)."""
    try:
        return fn(*args, **kwargs)
    except Exception as e:  # noqa: BLE001
        log_event("main", "qa_store_error", op=fn.__name__, error=f"{type(e).__name__}: {e}")
        return None


def _cancelled_answer(steps: list[dict]) -> str:
    """취소 응답 — 그때까지 끝난 단계만 짧게 (U7). 반쯤 된 결과가 결론처럼 보이지 않게 내용은 넣지 않는다."""
    done = list(dict.fromkeys(progress.AGENT_NAME.get(x["agent"], x["agent"]) for x in steps if x.get("status") == "ok"))
    if done:
        return (f"{cancel.CANCELLED_MESSAGE} 취소 전에 끝난 단계: {', '.join(done)}. "
                "중간 결과는 답으로 쓰지 않았습니다 — 필요하면 범위를 바꿔 다시 질문해 주세요.")
    return f"{cancel.CANCELLED_MESSAGE} 필요하면 범위를 바꿔 다시 질문해 주세요."


BUSY_MESSAGE = ("이 대화에서 이전 질문을 처리하는 중입니다. 끝난 뒤 다시 보내거나, "
                "처리 중인 화면에서 ■ 중단을 눌러 주세요.")
_session_locks: "dict[str, threading.Lock]" = {}
_locks_guard = threading.Lock()


def _try_lock(session_id: str) -> "threading.Lock | None":
    """세션 잠금을 기다리지 않고 시도 (B41). 잡으면 Lock, 이미 처리 중이면 None.
    잡기·풀기를 모두 guard 안에서 해야, 푼 뒤 지운 잠금 객체를 다른 요청이 들고 있는 일이 없다."""
    with _locks_guard:
        lock = _session_locks.setdefault(session_id, threading.Lock())
        return lock if lock.acquire(blocking=False) else None


def _unlock(session_id: str, lock: "threading.Lock") -> None:
    with _locks_guard:
        lock.release()
        _session_locks.pop(session_id, None)  # 쓰지 않는 잠금이 쌓이지 않게


def handle_chat(message: str, session_id: str | None = None, agent=None, user: UserInfo | None = None,
                trace_id: str | None = None, check_model=None) -> dict:
    """agent 인자는 테스트용(가짜 LLM 에이전트). user가 None이면 '사용자 정보 없는 요청' 규칙(평가 스크립트).
    같은 세션의 요청은 한 번에 하나만 — 동시에 오면 기다리지 않고 '처리 중' 안내 (B41: 대화 기억이 섞이는 것 방지)."""
    session_id = claim_session(session_id or uuid.uuid4().hex[:12], getattr(user, "user_id", None))  # 남의 세션이면 새 세션 (B43)
    lock = _try_lock(session_id)
    if lock is None:
        return _busy(message, session_id, user, trace_id)
    try:
        return _handle_chat(message, session_id, agent, user, trace_id, check_model)
    finally:
        _unlock(session_id, lock)


def _busy(message: str, session_id: str, user: UserInfo | None, trace_id: str | None) -> dict:
    tid = trace_id if progress.valid_client_trace(trace_id) else new_trace_id()
    log_event("main", "summary", trace_id=tid, session_id=session_id, status="busy", user=message,
              user_id=getattr(user, "user_id", None), dept=getattr(user, "dept", None))
    return {"trace_id": tid, "session_id": session_id, "answer": BUSY_MESSAGE, "status": "busy", "steps": [],
            "artifacts": [], "notes": [], "suggestions": []}


# ---------------- 접수·조회 (M-4, docs/async_chat_plan.md) ----------------
_executor = ThreadPoolExecutor(max_workers=int(os.getenv("MAIN_WORKERS", 8)), thread_name_prefix="main-job")


def submit_chat(message: str, session_id: str | None = None, agent=None, user: UserInfo | None = None,
                trace_id: str | None = None) -> dict:
    """접수만 하고 즉시 돌려준다. 실제 처리는 작업 스레드 → 끝나면 contracts.results에 저장.
    반환: {status: accepted, trace_id, session_id} 또는 바로 답이 정해지는 경우(busy) {status: done, result}."""
    session_id = claim_session(session_id or uuid.uuid4().hex[:12], getattr(user, "user_id", None))  # 남의 세션이면 새 세션 (B43)
    lock = _try_lock(session_id)  # 같은 세션 처리 중 → 접수하지 않고 바로 안내 (B41)
    if lock is None:
        busy = _busy(message, session_id, user, trace_id)
        return {"status": "done", "trace_id": busy["trace_id"], "session_id": session_id, "result": busy}
    tid = trace_id if progress.valid_client_trace(trace_id) else new_trace_id()
    user_id = getattr(user, "user_id", None)
    try:
        cancel.register_owner(tid, user_id)
        results.write(tid, {"status": "running", "user_id": user_id, "session_id": session_id, "started": time.time()})
    except Exception:
        _unlock(session_id, lock)
        raise

    def job() -> None:
        try:
            out = _handle_chat(message, session_id, agent, user, tid)
            results.update(tid, status="done", finished=time.time(), result=out)
        except Exception as e:  # noqa: BLE001 - 화면이 영원히 기다리지 않게 어떤 실패든 기록
            log_event("main", "exception", trace_id=tid, error=f"{type(e).__name__}: {e}", tb=traceback.format_exc())
            results.update(tid, status="error", finished=time.time(), error=f"{type(e).__name__}")
        finally:
            _unlock(session_id, lock)

    _executor.submit(job)
    return {"status": "accepted", "trace_id": tid, "session_id": session_id}


def _prior_texts(messages: list, before: int, qa_mode: bool) -> list[str]:
    """이 대화의 앞선 하위 결과(도구 메시지) — 기억으로 답할 때의 근거. qa 모드는 도구 결과가 없어 앞선 답을 근거로."""
    kinds = ("tool", "ai") if qa_mode else ("tool",)
    out = []
    for m in messages[:before]:
        if getattr(m, "type", "") in kinds:
            c = m.content
            out.append(c if isinstance(c, str) else "\n".join(str(b.get("text", "")) for b in c if isinstance(b, dict)))
    return out


def _check_answer(answer, steps, messages, before, message, qa_mode, cfg, elapsed, check_model, real_agent) -> dict:
    """검사 → (문제가 있으면) 도구 없는 단발 호출로 한 번 다시 쓰기. 테스트의 가짜 agent에서는 모델을 주입했을 때만 다시 쓴다."""
    model = check_model
    if model is None and real_agent:
        chk = ac.check(answer, steps, _prior_texts(messages, before, qa_mode), message)
        if chk.needs_repair:
            from agents.main_agent.agent import make_model
            model = make_model()
    return ac.run(answer, steps, _prior_texts(messages, before, qa_mode), message, model=model,
                  remaining_s=cfg.request_budget - elapsed)


def _replace_last_answer(agent, config: dict, new_messages: list, answer: str) -> None:
    """대화 기억의 마지막 답을 고친 답으로 덮어쓴다 (같은 메시지 ID → 교체). 못 바꿔도 답은 나간다."""
    from langchain_core.messages import AIMessage

    for m in reversed(new_messages):
        if getattr(m, "type", "") == "ai" and getattr(m, "id", None) and not (getattr(m, "tool_calls", None) or []):
            agent.update_state(config, {"messages": [AIMessage(content=answer, id=m.id)]}, as_node="model")
            return


def _handle_chat(message: str, session_id: str, agent, user: UserInfo | None, trace_id: str | None, check_model=None) -> dict:
    cfg = get_main_settings()
    session = get_session(session_id)
    trace_id = trace_id if progress.valid_client_trace(trace_id) else new_trace_id()

    qa_mode = cfg.memory == "qa"  # 실험: checkpoint 대신 질의응답 기록으로 대화 잇기 (T3 5-1)
    injected = agent is not None  # 테스트가 가짜 agent를 넣었나 — 그때는 답 검수용 실제 모델을 부르지 않는다
    agent = agent or (get_stateless_agent() if qa_mode else get_agent())

    prior_fetch = session.last_fetch()  # 기억으로 답하면 '언제 조회한 값인지' (T6)
    memo = session.memo(cfg.max_clarify, cfg.memory_fresh_min, requery=mem.wants_requery(message))
    content = f"[대화 메모]\n{memo}\n\n[사용자]\n{message}" if memo else message
    config = {"configurable": {"thread_id": session_id}, "recursion_limit": cfg.recursion_limit}

    answer, status, messages, before = "", "ok", [], 0
    main_err: tuple[str, int | None] | None = None
    with request_context(trace_id, 0, "main", user), st.turn_state(trace_id, session_id, message) as s:
        cancel.register_owner(trace_id, getattr(user, "user_id", None))  # 본인만 취소 가능 (U7)
        progress.emit("start", "agent", "Main 작업 시작", message[:60])
        _qa(qa_store.start_turn, trace_id, session_id, getattr(user, "user_id", None), getattr(user, "dept", None), message)
        try:
            if qa_mode:
                history = _qa(qa_store.recent_turns, session_id, cfg.qa_turns, exclude=trace_id) or []
                inputs = [m for t in history for m in ({"role": "user", "content": t["question"] or ""},
                                                       {"role": "assistant", "content": (t["answer"] or "")[:QA_ANSWER_CHARS]})]
                before = len(inputs)
                out = agent.invoke({"messages": inputs + [{"role": "user", "content": content}]},
                                   config={"recursion_limit": cfg.recursion_limit})
            else:
                fixed = repair_memory(agent, config)  # 이전 턴이 도구 호출 중에 끊겼으면 기억을 고친다 (B38)
                if fixed:
                    log_event("main", "memory_repaired", trace_id=trace_id, session_id=session_id, removed_ai_messages=fixed)
                try:
                    before = len(agent.get_state(config).values.get("messages", []))
                except Exception:  # noqa: BLE001 - 첫 턴이면 상태가 없다
                    before = 0
                try:
                    out = agent.invoke({"messages": [{"role": "user", "content": content}]}, config=config)
                except Exception as e:  # noqa: BLE001
                    if not is_dangling_error(e) or not repair_memory(agent, config):  # 이번 턴 안에서 끊긴 경우도 한 번 복구 후 재시도
                        raise
                    log_event("main", "memory_repaired", trace_id=trace_id, session_id=session_id, retry=True)
                    before = len(agent.get_state(config).values.get("messages", []))
                    out = agent.invoke({"messages": [{"role": "user", "content": content}]}, config=config)
            messages = out["messages"]
            answer = _final_text(messages[before:])
        except cancel.RequestCancelled:
            status = "cancelled"
        except GraphRecursionError:
            status, main_err = "recursion_limit", ("RECURSION_LIMIT", None)
        except Exception as e:  # noqa: BLE001 - 사용자에게는 문장으로, 스택은 로그로
            status, main_err = "error", classify_exception(e)  # Main 자신의 LLM 오류도 같은 코드표로 (T4)
            log_event("main", "exception", trace_id=trace_id, error=f"{type(e).__name__}: {e}", tb=traceback.format_exc(),
                      error_code=main_err[0], error_http=main_err[1])
        if cancel.is_cancelled(trace_id):  # 하위 agent·도구에서 멈췄거나 끝난 직후 취소 — 반쯤 된 결과는 버린다
            status = "cancelled"
        steps = [x.to_dict() for x in s.steps]
        checked, answer_before = None, ""
        if status == "ok" and answer and cfg.answer_check:  # 사용자가 보는 마지막 문장을 대조 (docs/main_answer_check_plan.md)
            try:
                checked = _check_answer(answer, steps, messages, before, message, qa_mode, cfg, s.elapsed(),
                                        check_model, real_agent=not injected)
                if checked["repaired"]:
                    answer_before, answer = answer, checked["answer"]  # 고치기 전 답은 로그에만 (검수가 무엇을 바꿨는지 보려고)
                    if not qa_mode:
                        _replace_last_answer(agent, config, messages[before:], answer)  # 다음 턴이 고치기 전 숫자를 이어 쓰지 않게
            except Exception as e:  # noqa: BLE001 - 검사가 실패해도 답은 나간다
                log_event("main", "answer_check_error", trace_id=trace_id, error=f"{type(e).__name__}: {e}")
        if status == "cancelled":
            answer = _cancelled_answer(steps)
        elif not answer:
            done = [x for x in steps if x["status"] == "ok"]
            answer = "요청을 끝까지 처리하지 못했습니다." + (
                " 지금까지 받은 결과는 호출 흐름과 산출물에서 확인할 수 있습니다." if done else " 잠시 후 다시 시도해 주세요.")
        progress.emit("end", "agent", {"ok": "Main 완료", "cancelled": "Main 취소됨"}.get(status, "Main 처리 중단"), status=status,
                      elapsed_ms=round(s.elapsed() * 1000))
        session.record_turn(message, steps, cancelled=status == "cancelled",
                            freshness=answer_freshness(steps, today()),  # 조회 시각·기준 시점도 함께 (T6)
                            asked=status == "ok" and "?" in answer[-300:])  # Main이 직접 되물음 → 다음 답과 합침 (C 방식)
        save_session(session)
        artifacts, seen = [], set()
        for x in steps:
            for a in x["artifacts"]:
                if a["id"] not in seen:
                    seen.add(a["id"])
                    artifacts.append(a)
        calls, inp, outp = _usage(messages, before)
        from contracts import llm_cache
        cache_read, cache_write = llm_cache.cache_tokens_of(messages[before:])  # 프롬프트 캐싱 효과
        log_event(
            "main", "summary", trace_id=trace_id, session_id=session_id, status=status, user=message,
            user_id=getattr(user, "user_id", None), dept=getattr(user, "dept", None),
            route=[x["agent"] for x in steps], step_status=[x["status"] for x in steps],
            tasks=[{"agent": x["agent"], "task": x["task"], "refs": x["refs"]} for x in steps],  # 지시문 추적용
            step_errors=[x.get("error") for x in steps],  # 단계별 실패 원인 — 실행 전에 막은 호출의 사유는 여기에만 남는다 (docs/flow_error_plan.md)
            answer=answer[:800], subcalls=s.subcalls,
            clarify_streak=session.clarify_streak, llm_calls=calls, input_tokens=inp, output_tokens=outp,
            cache_read_tokens=cache_read, cache_write_tokens=cache_write,
            answer_check=({"before": checked["before"], "repaired": checked["repaired"], "remaining": checked["remaining"],
                           "internal_left": checked.get("internal_left", []),
                           "skipped": checked["skipped"], "changed": bool(answer_before) and answer_before != answer,
                           "answer_before": answer_before[:800]} if checked else None),
            elapsed_s=round(s.elapsed(), 2),
        )
        if status == "cancelled":  # 취소: 중간 결과를 화면에 내놓지 않는다 — 답 문장('중간 결과는 쓰지 않았습니다')과 맞춘다 (U7)
            for x in steps:
                x["artifacts"] = []
            artifacts, notes, suggestions = [], [], []
            limits, fresh = [], None
        else:
            limits, fresh = answer_limits(steps), answer_freshness(steps, today())  # 답 머리: 확인할 점 · 기준 시점 (T1)
            left = ac.limit_note(checked["remaining"]) if checked else None  # 고쳐 쓴 뒤에도 남은 숫자는 밝힌다
            if left:
                limits.insert(0, left)
            if mem.is_memory_answer(steps, answer, status):  # 하위 호출 없이 데이터 값을 말함 = 기억 답 (T6)
                m_fresh, m_warn = mem.annotate(prior_fetch, message, today(), cfg.memory_fresh_min)
                fresh = m_fresh or fresh
                if m_warn:
                    limits.insert(0, m_warn)
            if main_err:  # Main 자신이 실패 (LLM API 오류 등) — 맨 앞에 원인 (T4)
                cause, action, retry = describe_error(main_err[0], "main", main_err[1])
                tag = main_err[0] + (f", HTTP {main_err[1]}" if main_err[1] and f"HTTP {main_err[1]}" not in cause else "")
                limits.insert(0, {"kind": "못 함", "text": f"Main: {cause} ({tag}) — {action}", "code": main_err[0],
                                  "retry": retry, "agent": "main"})
            notes = collect_notes(steps)  # 판단 근거 '어떻게 찾았나' (U0)
            try:
                suggestions = build_suggestions(message, steps, notes, user, limits)  # 다음 질문 추천 (U3) + 다시 시도 (T4)
            except Exception as e:  # noqa: BLE001 - 추천이 실패해도 답은 나간다
                log_event("main", "suggest_error", trace_id=trace_id, error=f"{type(e).__name__}: {e}")
                suggestions = []
        _qa(qa_store.finish_turn, trace_id, answer=answer, status=status, route=[x["agent"] for x in steps],
            steps=[{"agent": x["agent"], "status": x["status"], "task": x["task"], "refs": x["refs"],
                    "elapsed_ms": x["elapsed_ms"], "artifacts": [a["id"] for a in x["artifacts"]]} for x in steps],
            limits=limits, freshness=fresh, llm_calls=calls, input_tokens=inp, output_tokens=outp,
            elapsed_s=round(s.elapsed(), 2))  # 질의응답 기록 (T3)
    return {"trace_id": trace_id, "session_id": session_id, "answer": answer, "steps": steps, "artifacts": artifacts,
            "notes": notes, "suggestions": suggestions, "limits": limits, "freshness": fresh}


@asynccontextmanager
async def _lifespan(_app):
    """기동 시: 이전 프로세스가 처리하던 요청은 사라졌다 → 'lost'로 바꿔 화면이 영원히 기다리지 않게 (M-4)."""
    n = results.mark_running_lost()
    m = _qa(qa_store.mark_running_lost) or 0  # 질의응답 기록도 같은 처리 (T3)
    if n or m:
        log_event("main", "results_lost", count=n, qa_turns=m)
    import asyncio

    # 하위 agent 계약 버전 확인 (저장소 분리 대비) — 기다리지 않는다. 꺼져 있으면 첫 호출 응답에서 다시 판정
    asyncio.get_running_loop().run_in_executor(None, compat.probe, ["db", "analysis", "codegen"])
    yield


app = FastAPI(title="main agent", version=CONTRACT_VERSION, lifespan=_lifespan)


@app.get("/health")
def health() -> dict:
    # 하위 agent별 계약 버전 판정 (ok·warn·block·unknown·down) — 운영자가 배포 버전 어긋남을 바로 본다
    return {"status": "ok", "agent": "main", "contract": CONTRACT_VERSION, "agents": compat.seen()}


@app.post("/chat")
def chat(body: ChatIn) -> dict:
    user = resolve_user(body.user_id)
    if user is None:  # 등록되지 않은 사용자 → 아무 도구도 쓰지 않고 거절
        return {"trace_id": "-", "session_id": body.session_id or "-", "steps": [], "artifacts": [],
                "answer": f"[권한 없음] 등록되지 않은 사용자입니다: {body.user_id}"}
    return handle_chat(body.message, body.session_id, user=user, trace_id=body.trace_id)


@app.post("/chat/submit")
def chat_submit(body: ChatIn) -> dict:
    """접수·조회 방식 (M-4): 즉시 요청 번호를 돌려주고 답은 contracts.results에 남긴다. 동기 /chat은 평가 스크립트용으로 유지."""
    user = resolve_user(body.user_id)
    if user is None:
        return {"status": "done", "trace_id": "-", "session_id": body.session_id or "-",
                "result": {"trace_id": "-", "session_id": body.session_id or "-", "steps": [], "artifacts": [],
                           "answer": f"[권한 없음] 등록되지 않은 사용자입니다: {body.user_id}"}}
    return submit_chat(body.message, body.session_id, user=user, trace_id=body.trace_id)

