"""실패 원인 코드표 (T4, docs/failure_handling_plan.md).

코드마다: 화면 문구(원인) · 사용자 할 일 · 다시 시도해 볼 만한가. 코드를 추가하려면 표에 한 줄.
원인 문구에 내부 정보(SQL, 파일 경로, API 키, 스택)를 넣지 않는다 — 상세는 로그·qa_turn에 (trace로 찾음).
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Code:
    cause: str  # {agent}·{http}·{secs} 자리 표시 가능
    action: str
    retry: bool


CODES: dict[str, Code] = {
    "AGENT_DOWN": Code("{agent} 서버에 연결하지 못했습니다", "잠시 후 다시 시도하고, 계속되면 관리자에게 문의하세요", True),
    "AGENT_HTTP": Code("{agent} 서버 오류 (HTTP {http}{http_desc})", "잠시 후 다시 시도하고, 계속되면 관리자에게 문의하세요", True),
    "AGENT_TIMEOUT": Code("{agent}가 시간 안에 끝나지 못했습니다", "기간·대상을 좁혀 다시 요청하세요", True),
    "CONTRACT_MISMATCH": Code("{agent}와 통신 규격(계약) 버전이 맞지 않습니다", "관리자에게 문의하세요 (agent 배포 버전 확인)", False),
    "BAD_CONTRACT": Code("{agent} 응답 형식이 맞지 않습니다", "관리자에게 문의하세요", False),
    "LLM_RATE_LIMIT": Code("AI 모델 사용량 한도를 넘었습니다 (HTTP {http})", "1~2분 뒤 다시 시도하세요", True),
    "LLM_OVERLOADED": Code("AI 모델이 일시적으로 혼잡합니다 (HTTP {http})", "잠시 후 다시 시도하세요", True),
    "LLM_SERVER": Code("AI 모델 서버 오류입니다 (HTTP {http})", "잠시 후 다시 시도하세요", True),
    "LLM_AUTH": Code("AI 모델 인증에 실패했습니다 (HTTP {http})", "관리자에게 문의하세요 (API 키 확인)", False),
    "LLM_BAD_REQUEST": Code("AI 모델이 요청을 받지 않았습니다 (HTTP {http}) — 입력이 너무 길 수 있습니다", "질문을 나눠서 보내 주세요", False),
    "LLM_CONNECT": Code("AI 모델에 연결하지 못했습니다", "잠시 후 다시 시도하세요", True),
    "LLM_TIMEOUT": Code("AI 모델 응답이 너무 늦었습니다", "잠시 후 다시 시도하세요", True),
    "DB_TIMEOUT": Code("DB 쿼리가 제한 시간 안에 끝나지 않았습니다", "기간·대상을 좁혀 다시 요청하세요", True),
    "DB_SCOPE": Code("원시 데이터는 대상·기간을 좁혀야 조회됩니다", "설비·웨이퍼·기간을 지정해 주세요", False),
    "DB_ERROR": Code("DB 조회를 완료하지 못했습니다", "질문을 바꿔서 다시 요청하세요", True),
    "NOT_ALLOWED": Code("부서 권한이 없습니다", "권한은 시스템 관리자에게 문의하세요", False),
    "RECURSION_LIMIT": Code("처리 단계가 너무 많아 멈췄습니다", "질문을 나눠서 보내 주세요", True),
    "BLOCKED": Code("앞 단계가 실패해 실행하지 않았습니다", "앞 단계를 먼저 다시 시도하세요", False),
    "TASK_REJECTED": Code("조회 요청이 전달 규칙에 맞지 않아 실행하지 않았습니다", "같은 질문을 다시 보내 주세요", True),
    "BUDGET": Code("요청 시간 예산이 거의 다 되어 실행하지 않았습니다", "기간·대상을 좁혀 다시 요청하세요", True),
    "CALL_LIMIT": Code("한 요청에서 부를 수 있는 단계 수를 넘었습니다", "질문을 나눠서 보내 주세요", True),
    "INTERNAL": Code("{agent} 내부 오류입니다", "잠시 후 다시 시도하고, 계속되면 관리자에게 문의하세요", True),
}

HTTP_DESC = {500: " 내부 오류", 501: " 지원하지 않는 기능", 502: " 중계 서버 문제", 503: " 일시 중단", 504: " 중계 시간 초과"}
AGENT_LABEL = {"db": "DB agent", "analysis": "분석 agent", "codegen": "코드 생성 agent", "main": "Main"}


def llm_code(status: int | None) -> str:
    if status == 429:
        return "LLM_RATE_LIMIT"
    if status in (529, 503):
        return "LLM_OVERLOADED"
    if status in (401, 403):
        return "LLM_AUTH"
    if status in (400, 413):
        return "LLM_BAD_REQUEST"
    return "LLM_SERVER"


def classify_exception(e: BaseException) -> tuple[str, int | None]:
    """handler 밖으로 나온 예외 → (코드, HTTP 상태). 감싸인 예외(__cause__·__context__)까지 본다."""
    seen = set()
    cur: BaseException | None = e
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        name = type(cur).__name__
        mod = type(cur).__module__ or ""
        if name == "GraphRecursionError":
            return "RECURSION_LIMIT", None
        if mod.startswith("anthropic"):
            status = getattr(cur, "status_code", None)
            if isinstance(status, int):
                return llm_code(status), status
            if "Timeout" in name:
                return "LLM_TIMEOUT", None
            if "Connection" in name:
                return "LLM_CONNECT", None
        cur = cur.__cause__ or cur.__context__
    return "INTERNAL", None


def describe(code: str | None, agent: str | None = None, http: int | None = None) -> tuple[str, str, bool]:
    """(원인 문장, 할 일, 다시 시도 가능)."""
    c = CODES.get(code or "INTERNAL", CODES["INTERNAL"])
    cause = c.cause.format(agent=AGENT_LABEL.get(agent or "", agent or "하위 agent"), http=http or "?",
                           http_desc=HTTP_DESC.get(http or 0, ""))
    retry = c.retry and not (code == "AGENT_HTTP" and http == 501)  # 지원하지 않는 기능은 다시 해도 같다
    return cause, c.action, retry
