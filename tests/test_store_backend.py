"""R4: 데이터를 위치로 주고받는 계약 — 저장 백엔드 교체, 산출물 위치 정보, 직접 경로 사용 금지 (LLM 없음)."""
import os
import re
import shutil
import secrets
from pathlib import Path

import pandas as pd
import pytest

from contracts import store
from contracts.context import request_context
from contracts.schemas import AgentResponse, Artifact, UserInfo

ROOT = Path(__file__).resolve().parent.parent
PROC = UserInfo(user_id="proc01", dept="공정설계")


class FlatBackend:
    """다른 저장 배치(날짜 폴더 없이 한 폴더) — store가 로컬 배치를 가정하지 않는지 확인용. S3 대역."""

    def __init__(self, root: Path):
        self.root = root

    def _p(self, kind, name):
        return self.root / f"{kind}__{name}"

    def new_tmp_dir(self, kind, name):
        d = self.root / f".tmp-{secrets.token_hex(4)}"
        d.mkdir(parents=True)
        return d

    def put_file(self, kind, name, src):
        os.replace(src, self._p(kind, name))

    def put_dir(self, kind, name, src_dir):
        shutil.move(str(src_dir), str(self._p(kind, name)))

    def local_path(self, kind, name):
        p = self._p(kind, name)
        if not p.exists():
            raise store.StoreError(f"없음: {name}")
        return p

    def exists(self, kind, name):
        return self._p(kind, name).exists()

    def uri(self, kind, name):
        return f"flat://{kind}/{name}"

    def size(self, kind, name):
        return self.local_path(kind, name).stat().st_size

    def cleanup(self, now):
        return 0


@pytest.fixture
def flat(tmp_path, monkeypatch):
    b = FlatBackend(tmp_path / "flat")
    b.root.mkdir()
    monkeypatch.setattr(store, "backend", lambda: b)
    return b


def test_all_kinds_work_on_another_backend(flat):
    from contracts.analysis_schema import AnalysisRecord
    from contracts.config import get_settings
    import json
    raw = json.loads((get_settings().mock_data_dir / "mock_responses" / "tr-demo-a1.json").read_text(encoding="utf-8"))
    with request_context("tr-r4flat001", 1, "db", PROC):
        rid = store.save_result("tr-r4flat001", pd.DataFrame({"x": range(60)}))
        aid = store.save_analysis(AnalysisRecord.model_validate(raw))
        cid = store.save_chart("tr-r4flat001", {"type": "bar", "x": "a", "y": ["b"], "rows": []})
        code_id, tmp = store.new_artifact_dir("tr-r4flat001")
        (tmp / "a.cpp").write_text("int main(){}", encoding="utf-8")
        store.commit_artifact(code_id, tmp)

        assert len(store.load_result(rid)) == 60 and store.local_path(rid).exists()
        assert store.load_analysis(aid).analysis_id == aid and store.load_chart(cid)["chart_id"] == cid
        assert (store.artifact_dir(code_id) / "a.cpp").exists()
        assert all(store.exists(i) for i in (rid, aid, cid, code_id))
        assert store.owner(rid)["user_id"] == "proc01"  # 메타도 백엔드 경유
        art = store.make_artifact("result", rid, "s", rows=60)
    assert (art.uri, art.format, art.rows) == (f"flat://result/{rid}.parquet", "parquet", 60) and art.bytes > 0
    files = sorted(p.name for p in flat.root.iterdir() if not p.name.startswith(".tmp"))
    assert f"result__{rid}.parquet" in files and f"code__{code_id}" in files
    with request_context("tr-r4flat002", 1, "web", UserInfo(user_id="hr01", dept="인사")):
        with pytest.raises(store.StoreAccessError):
            store.load_result(rid)  # 권한 확인도 백엔드와 무관하게 동작


def test_local_backend_artifact_has_file_uri():
    with request_context("tr-r4local01", 1, "db", PROC):
        rid = store.save_result("tr-r4local01", pd.DataFrame({"x": [1]}))
        art = store.make_artifact("result", rid, "s", rows=1)
    assert art.uri.startswith("file:///") and art.uri.endswith(f"{rid}.parquet") and art.format == "parquet"


def test_describe_missing_is_empty_not_error():
    d = store.describe("tr-none-r000000")
    assert d["uri"] is None and d["format"] == "parquet"


def test_s3_backend_is_a_stub_with_path_rule(monkeypatch):
    monkeypatch.setenv("STORE_S3_BUCKET", "fab-bucket")
    b = store.S3Backend()
    assert b.key("result", "x.parquet", "공정설계", "proc01", "tr-1") == "fab-agents/results/공정설계/proc01/tr-1/x.parquet"
    with pytest.raises(NotImplementedError):
        b.put_file("result", "x", Path("x"))
    assert b.cleanup(0) == 0
    monkeypatch.delenv("STORE_S3_BUCKET")
    with pytest.raises(store.StoreError):
        store.S3Backend()


def test_contract_is_backward_compatible():
    old = AgentResponse.model_validate({"status": "ok", "artifacts": [{"kind": "result", "id": "tr-a-r1", "summary": "s"}]})
    assert old.artifacts[0].uri is None  # 1.3 형식도 읽힌다
    new = Artifact(kind="result", id="tr-a-r1", summary="s", uri="s3://b/k", format="parquet", rows=10, bytes=5)
    assert Artifact.model_validate(new.model_dump()) == new


def test_no_direct_path_access_outside_store():
    """agent·웹이 저장소 파일 경로를 직접 만들거나 옛 result_path를 쓰지 않는다 — 위치는 store만 안다."""
    bad = re.compile(r"result_path\(|shared_dir\s*/\s*\"(results|analysis|charts|artifacts)\"|store\._(find|base|today)")
    hits = []
    for folder in ("agents", "web", "eval"):
        for p in (ROOT / folder).rglob("*.py"):
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if bad.search(line):
                    hits.append(f"{p.relative_to(ROOT)}:{i}: {line.strip()}")
    assert not hits, "\n".join(hits)
