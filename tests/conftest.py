import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def tmp_shared(tmp_path, monkeypatch):
    """테스트마다 공유 저장소를 임시 폴더로."""
    monkeypatch.setenv("SHARED_DIR", str(tmp_path / "shared"))
    return tmp_path / "shared"
