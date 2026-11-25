"""python -m agents.main_agent → 127.0.0.1:3700 (worker 1개)"""
import uvicorn

from agents.main_agent.server import app
from contracts.config import get_settings


def main() -> None:
    uvicorn.run(app, host="127.0.0.1", port=get_settings().agent_port("main"), workers=1, log_level="warning")


if __name__ == "__main__":
    main()
