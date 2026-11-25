"""python -m agents.db_agent → 127.0.0.1:3701"""
from agents.db_agent.handler import handle
from agents.db_agent.knowledge import get_knowledge
from contracts.config import get_settings
from contracts.log_utils import log_event
from contracts.server import serve


def main() -> None:
    diff = get_knowledge().diff_with_db(get_settings().fab_db_path)
    if diff:
        log_event("db", "schema_mismatch", problems=diff)
    serve("db", handle)


if __name__ == "__main__":
    main()
