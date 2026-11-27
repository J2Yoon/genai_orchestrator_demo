"""환경변수 기반 설정. 주소·포트·키는 코드에 박지 않는다 (원본 architecture-guide 3·10장)."""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

DEFAULT_PORTS = {"main": 3700, "db": 3701, "analysis": 3702, "codegen": 3703}

# 바깥쪽 호출이 안쪽보다 길어야 한다 (DB 쿼리 30 < DB 60 < codegen 240 < 분석 360 < main 600)
# 분석 180→300: Sonnet 4.6에서 DB 호출 1회가 10~20초라 원인 분석(DB 3~5회 + 계산)이 180초를 넘는다 (2026-11-25)
# 분석 300→360 (Q1, 2026-11-27): 원인 분석이 260~290초라 결과 검사 후 보완 요청(50초 이상 남아야 함)을 할 시간이 없었다
#   — P2 5회 중 숫자 문제가 난 2회 모두 시간 부족으로 보완 생략. Main 예산 540초(답 작성 몫 45초) 안이라 Main 쪽 변경은 없다
TIMEOUTS = {"db_query": 30, "db": 60, "analysis": 360, "codegen": 240, "main": 600}

DEFAULT_MODELS = {
    # 사용자 결정(2026-11-24): 모든 agent를 Sonnet 4.6으로 (GLM-5.2와 비슷한 수준으로 맞춤).
    # LLM_MODEL_{AGENT} 환경변수로 개별 변경 가능
    "main": "claude-sonnet-4-6",
    "codegen": "claude-sonnet-4-6",
    "analysis": "claude-sonnet-4-6",
    "db": "claude-sonnet-4-6",
    "db_structurer": "claude-sonnet-4-6",
}


def _path(name: str, default: Path) -> Path:
    value = os.getenv(name)
    p = Path(value) if value else default
    return p if p.is_absolute() else PROJECT_ROOT / p


@dataclass(frozen=True)
class Settings:
    shared_dir: Path
    fab_db_path: Path
    mock_data_dir: Path

    def agent_url(self, agent: str) -> str:
        return os.getenv(f"{agent.upper()}_AGENT_URL", f"http://127.0.0.1:{DEFAULT_PORTS[agent]}")

    def agent_port(self, agent: str) -> int:
        return int(os.getenv(f"{agent.upper()}_AGENT_PORT", DEFAULT_PORTS[agent]))

    def model(self, agent: str) -> str:
        return os.getenv(f"LLM_MODEL_{agent.upper()}", DEFAULT_MODELS[agent])


def get_settings() -> Settings:
    return Settings(
        shared_dir=_path("SHARED_DIR", PROJECT_ROOT / "shared"),
        fab_db_path=_path("FAB_DB_PATH", PROJECT_ROOT / "mock_data" / "db" / "fab.db"),
        mock_data_dir=_path("MOCK_DATA_DIR", PROJECT_ROOT / "mock_data"),
    )
