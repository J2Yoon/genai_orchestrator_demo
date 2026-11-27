"""통신 계약 v1.1 (AGENT_DESIGN.md 4장).

v1.0(원본) 대비 추가: AgentName에 codegen, AgentRequest.input_refs,
AgentResponse.artifacts / error_kind / missing. 모두 기본값 있는 선택 필드(호환 변경).
"""
from typing import Literal

from pydantic import BaseModel, Field

CONTRACT_VERSION = "1.10.0"  # 1.10: contract 칸 (저장소 분리 시 버전 대조, docs/compat_check_plan.md) / 1.2: chart / 1.3: AgentRequest.user / 1.4: Artifact 위치 정보 (R4) / 1.5: trace_notes 판단 근거 (U0) / 1.6: cancelled (U7) / 1.7: time_budget_s (M-7) / 1.8: NoteKind 시점 (T1) / 1.9: error_code·error_http·caused_by (T4)
MAX_DEPTH = 2

AgentName = Literal["main", "analysis", "db", "codegen"]
ErrorKind = Literal["missing_info", "not_allowed", "system", "cancelled"]
ArtifactKind = Literal["result", "analysis", "code", "chart"]


class UserInfo(BaseModel):
    """요청한 사람. 부서는 서버가 사용자 목록(config/users.json)에서 찾아 채운다 — 화면이 보낸 부서는 믿지 않는다."""
    user_id: str
    dept: str


class AgentRequest(BaseModel):
    task: str  # 자기완결적 자연어 지시 (대화 history 금지)
    trace_id: str  # main이 생성
    depth: int = 0  # 호출할 때마다 +1
    input_refs: list[str] = Field(default_factory=list)  # 참조할 result_id / analysis_id / artifact_id
    user: UserInfo | None = None  # 1.3: 도구 권한 판정용. 없으면 '사용자 없음' 규칙(평가·개발 스크립트)
    # 1.7 (M-7): 호출자가 기다려 줄 남은 시간(초). 절대 시각이 아니라 남은 초 — 받는 쪽이 자기 시계로 마감을 계산(서버 간 시계 차이 무관).
    # 지나면 하위 agent도 스스로 멈춘다. 없으면 제한 없음(옛 호출자·평가 스크립트).
    time_budget_s: float | None = None
    contract: str | None = None  # 1.10: 보내는 쪽 계약 버전 — 받는 쪽이 MAJOR 불일치면 거절 (contracts/compat.py)


class Artifact(BaseModel):
    kind: ArtifactKind
    id: str
    summary: str  # 사람이 읽는 한 줄 설명
    # 1.4 (R4): 데이터를 값이 아니라 위치로 — 저장 위치가 바뀌어도(로컬 → S3) 계약은 그대로. 모두 선택 필드(호환 변경)
    uri: str | None = None  # file://… / s3://…  (읽을 때는 store 함수로. 직접 열지 말 것)
    format: str | None = None  # parquet / json / dir
    rows: int | None = None  # 결과 표의 행 수
    bytes: int | None = None


NoteKind = Literal["전달", "해석", "조건", "데이터", "시점", "방법", "출처", "가정", "검증"]  # 시점: 1.8 데이터 반영 시각 (T1)
NOTE_ORDER = ("전달", "해석", "조건", "데이터", "시점", "방법", "출처", "가정", "검증")


class TraceNote(BaseModel):
    """판단 근거 한 줄 (1.5, U0). LLM이 사후에 지어낸 설명이 아니라 **실제 실행 기록**(구조화 결과, 실행한 SQL,
    읽은 skill, 사실 수집 결과)에서 코드가 만든다. 화면의 '어떻게 찾았나'에 그대로 나온다."""
    kind: NoteKind
    text: str
    agent: str | None = None  # 어느 agent의 기록인가 (모을 때 채움)


class AgentResponse(BaseModel):
    status: Literal["ok", "error"]
    result: str = ""  # 요약된 최종 답
    result_id: str | None = None  # (v1.0 호환) 큰 데이터 참조
    artifacts: list[Artifact] = Field(default_factory=list)
    trace_notes: list[TraceNote] = Field(default_factory=list)  # 1.5: 판단 근거 (U0)
    error: str | None = None  # 사람이 읽을 수 있는 실패 사유
    error_kind: ErrorKind | None = None
    missing: list[str] = Field(default_factory=list)  # 빠진 항목 (error_kind=missing_info)
    # 1.9 (T4): 실패 원인 코드 (contracts/errors.py 코드표). error_kind는 처리 갈래용으로 그대로 둔다
    error_code: str | None = None
    error_http: int | None = None  # 원인이 HTTP 응답이면 상태 코드 (501, 529 …)
    caused_by: dict | None = None  # 하위 agent 실패 때문이면 {agent, error_code, error_http}
    contract: str | None = None  # 1.10: 응답한 쪽 계약 버전 (make_app이 채움)

    @classmethod
    def ok(cls, result: str, artifacts: list[Artifact] | None = None, result_id: str | None = None) -> "AgentResponse":
        return cls(status="ok", result=result, artifacts=artifacts or [], result_id=result_id)

    @classmethod
    def fail(cls, error: str, kind: ErrorKind = "system", missing: list[str] | None = None,
             code: str | None = None, http: int | None = None) -> "AgentResponse":
        if kind == "missing_info" and not error.startswith("[정보 부족]"):
            error = f"[정보 부족] {error}"
        if code is None and kind == "not_allowed":
            code = "NOT_ALLOWED"
        return cls(status="error", error=error, error_kind=kind, missing=missing or [], error_code=code, error_http=http)


class ProgressEvent(BaseModel):
    trace_id: str
    agent: AgentName
    type: Literal["start", "progress", "done", "error"]
    step: str  # 영문 snake_case
    message: str = Field(max_length=40)  # 사용자용 문장
    depth: int
    ts: float
    detail: dict | None = None  # 디버깅용, 브라우저로 보내지 않음
