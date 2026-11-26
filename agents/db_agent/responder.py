"""③ 결과 정리 (plan.md 3.6). 응답 숫자는 LLM 문장이 아니라 실제 DataFrame에서 만든다.

응답 형식(평가기와의 약속):
  [조건] ...           ← LLM 최종 메시지에서
  [가정] ...           ← 있으면
  N행, 컬럼: ...
  ```csv ...```        ← 50행 이하
  (50행 초과면 csv 대신 샘플 3행 + artifacts에 result_id)
"""
import re

from agents.db_agent.state import RequestState
from contracts import store
from contracts.schemas import AgentResponse

_TAG = re.compile(r"^\s*\[(조건|가정)\]\s*(.+)$", re.M)


def final_text(messages: list) -> str:
    """에이전트 마지막 AI 메시지의 텍스트 (thinking 블록 제외)."""
    for m in reversed(messages):
        if getattr(m, "type", "") != "ai":
            continue
        c = m.content
        if isinstance(c, str):
            return c.strip()
        parts = [b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"]
        text = "\n".join(p for p in parts if p).strip()
        if text:
            return text
    return ""


def build_response(state: RequestState, text: str, structured=None) -> AgentResponse:
    """structured: ① 구조화 결과(있으면). LLM이 [조건]/[가정]을 빠뜨리면 여기서 채운다."""
    if state.safety_violation:
        return AgentResponse.fail(f"조회 전용 agent라 처리할 수 없는 요청입니다: {state.safety_violation}", kind="not_allowed")

    if "[처리 불가]" in text:
        return AgentResponse.fail(text[text.index("[처리 불가]"):].replace("[처리 불가]", "").strip()
                                  or "처리할 수 없는 요청입니다.", kind="not_allowed")
    if "[정보 부족]" in text:
        body = text[text.index("[정보 부족]"):].replace("[정보 부족]", "").strip()
        return AgentResponse.fail(body or "요청에 필요한 정보가 부족합니다.", kind="missing_info", missing=_missing_items(body))

    if state.last_ok_df is None:
        last = state.attempts[-1].message if state.attempts else "조회를 실행하지 않았습니다."
        reason = state.stopped or "답이 되는 조회 결과를 만들지 못했습니다."
        last_kind = state.attempts[-1].kind if state.attempts else ""
        code = {"timeout": "DB_TIMEOUT", "needs_scope": "DB_SCOPE"}.get(last_kind, "DB_ERROR")  # 원인 코드 (T4)
        return AgentResponse.fail(f"{reason} 마지막 오류: {last}", code=code)

    df = state.last_ok_df
    tags = {k: v.strip() for k, v in _TAG.findall(text)}
    if structured is not None:
        tags.setdefault("조건", structured.condition_summary)
        if structured.assumptions and "가정" not in tags:
            tags["가정"] = "; ".join(structured.assumptions)
    head = []
    if "조건" in tags:
        head.append(f"[조건] {tags['조건']}")
    if "가정" in tags:
        head.append(f"[가정] {tags['가정']}")
    cols = ", ".join(map(str, df.columns))

    if len(df) <= store.SMALL_RESULT_ROWS:
        body = f"{len(df)}행, 컬럼: {cols}\n```csv\n{df.to_csv(index=False)}```"
        return AgentResponse.ok("\n".join([*head, body]))

    rid = store.save_result(state.trace_id or "tr-db", df)
    sample = df.head(store.SAMPLE_ROWS).to_csv(index=False).strip()
    body = f"{len(df)}행, 컬럼: {cols} (전체 데이터는 result_id {rid})\n샘플 {store.SAMPLE_ROWS}행:\n{sample}"
    return AgentResponse.ok(
        "\n".join([*head, body]),
        artifacts=[store.make_artifact("result", rid, f"{tags.get('조건', '조회 결과')} · {len(df)}행", rows=len(df))],
    )


def _missing_items(body: str) -> list[str]:
    """'기간', '대상' 등 흔한 항목명을 뽑는다 (없으면 빈 목록, 문장은 error에 그대로 있음)."""
    keys = ["기간", "대상", "제품", "Lot", "설비", "챔버", "지표", "센서", "공정"]
    return [k for k in keys if k in body]
