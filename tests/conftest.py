import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def tmp_shared(tmp_path, monkeypatch):
    """테스트마다 공유 저장소를 임시 폴더로."""
    monkeypatch.setenv("SHARED_DIR", str(tmp_path / "shared"))
    monkeypatch.setenv("TOOL_AUDIT_PATH", str(tmp_path / "shared" / "logs" / "tool_audit.jsonl"))  # 실제 감사 로그 오염 방지
    return tmp_path / "shared"
