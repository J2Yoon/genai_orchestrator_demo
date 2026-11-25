"""python -m agents.analysis_agent → 127.0.0.1:3702"""
from agents.analysis_agent.handler import handle
from contracts.server import serve


def main() -> None:
    serve("analysis", handle)


if __name__ == "__main__":
    main()
