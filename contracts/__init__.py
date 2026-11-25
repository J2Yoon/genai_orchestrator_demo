"""네 에이전트가 공유하는 통신 계약과 공통 유틸.

규칙(원본 agent-contracts와 동일):
- 필드 추가는 기본값 있는 선택 필드로만. 깨는 변경은 /v2 + 메이저 버전 업.
- 각 에이전트는 이 패키지를 import해서 쓴다. 스키마를 복사·수정하지 않는다.
"""
from contracts.schemas import (
    CONTRACT_VERSION,
    MAX_DEPTH,
    AgentName,
    AgentRequest,
    AgentResponse,
    Artifact,
    ErrorKind,
    ProgressEvent,
)

__all__ = [
    "CONTRACT_VERSION",
    "MAX_DEPTH",
    "AgentName",
    "AgentRequest",
    "AgentResponse",
    "Artifact",
    "ErrorKind",
    "ProgressEvent",
]
