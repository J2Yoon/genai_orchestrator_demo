"""A1 문서 검색."""
from rag.index import chunk_document, get_index, search_text, tokenize
from contracts.config import get_settings


def test_tokenize_handles_korean_particles():
    assert "파티" in tokenize("파티클이") and "티클" in tokenize("파티클을")
    assert "rf_refl_pwr" in tokenize("RF_REFL_PWR 상승")


def test_chunks_have_doc_id_and_heading():
    chunks = chunk_document(get_settings().mock_data_dir / "rag_docs" / "troubleshooting_guide.md")
    assert all(c.doc_id == "TS-YLD-001" for c in chunks)
    assert any("Edge 영역 Particle" in c.heading for c in chunks)


def test_edge_particle_reflected_power_finds_troubleshooting():
    hits = get_index().search("엣지 파티클 증가 반사전력 상승 원인", k=3)
    ids = [c.doc_id for c, _ in hits]
    assert "TS-YLD-001" in ids or "MAN-ETCH-001" in ids
    assert ids[0] in ("TS-YLD-001", "MAN-ETCH-001", "MAN-ETCH-002")  # 002: RF 매처 매뉴얼 발췌(pdf)


def test_other_queries():
    assert get_index().search("스크래치 패드 수명 PAD_TEMP", 1)[0][0].doc_id in ("MAN-CMP-001", "TS-YLD-001")
    assert get_index().search("공통성 분석 카이제곱 저수율 정의", 1)[0][0].doc_id == "SOP-YLD-002"
    assert get_index().search("인터록 HOLD WARN 임계치 설정 기준", 1)[0][0].doc_id == "POL-FDC-001"


def test_search_text_format():
    out = search_text("FDC 인터록 임계치")
    assert out.startswith("[") and "doc_id" in out
    assert search_text("zzzz qqqq").startswith("관련 문서를 찾지 못했다")


def test_pdf_and_txt_docs_are_indexed():
    ids = {c.doc_id for c in get_index().chunks}
    assert {"MAN-ETCH-002", "MEMO-SHIFT-011"} <= ids


def test_superseded_policy_ranks_below_current_and_is_marked():
    from rag.index import search_text
    hits = get_index().search("인터록 HOLD 연속 판정 기준", k=5)
    statuses = [c.status for c, _ in hits if c.doc_id == "POL-FDC-001"]
    assert statuses and statuses[0] == "current"
    assert "구판 — 대체됨" not in search_text("인터록 HOLD 연속 판정 기준", k=1)
    assert "구판 — 대체됨" in search_text("단발 판정 평균 + 4σ 구판", k=5)
