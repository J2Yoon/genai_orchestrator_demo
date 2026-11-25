"""python -m agents.codegen_agent → 127.0.0.1:3703"""
from agents.codegen_agent.handler import handle
from agents.codegen_agent.setup_deps import is_ready
from contracts.log_utils import log_event
from contracts.server import serve


def main() -> None:
    if not is_ready():
        log_event("codegen", "deps_missing", message="GoogleTest 캐시 없음: python -m agents.codegen_agent.setup_deps")
    serve("codegen", handle)


if __name__ == "__main__":
    main()
