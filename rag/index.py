"""RAG 문서 검색 (분석·codegen 공용). 데모 규모라 BM25 + 헤딩 단위 청크로 시작한다.

- 문서: mock_data/rag_docs/ 의 md(frontmatter) · pdf(첫 줄 'key: value' 머리말) · txt(같은 머리말 + '=== ' 메모 구분)
- 청크: md는 '## ' / '### ' 헤딩, pdf는 '1. 제목' 줄, txt는 메모 1건 단위
- 개정 전 구판(status: superseded)은 점수를 낮추고 결과에 [구판 — 대체됨] 표시
- 토큰: 영문·숫자·밑줄 단어 + 한글은 글자 2-gram (조사가 붙어도 매칭되게)
"""
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from rank_bm25 import BM25Okapi

from contracts.config import get_settings

_WORD = re.compile(r"[a-z0-9_]+")
_HANGUL = re.compile(r"[가-힣]+")


# 문서가 영어 용어(Edge, Particle)와 한글(엣지, 파티클)을 섞어 쓰므로 검색어를 양쪽으로 넓힌다
_SYNONYMS = {
    "엣지": "edge", "가장자리": "edge", "센터": "center", "중앙": "center",
    "파티클": "particle", "이물": "particle", "스크래치": "scratch", "긁힘": "scratch",
    "잔류물": "residue", "보이드": "void", "패턴": "pattern",
    "반사전력": "rf_refl_pwr reflected", "패드": "pad pad_temp", "인터록": "interlock fdc",
    "임계치": "threshold warn hold", "수율": "yield", "식각": "etch", "연마": "cmp", "증착": "cvd",
    "정비": "pm", "알람": "alarm", "매처": "matcher",
}


def expand_query(query: str) -> str:
    extra = [en for ko, en in _SYNONYMS.items() if ko in query]
    return query + " " + " ".join(extra) if extra else query


def tokenize(text: str) -> list[str]:
    t = text.lower()
    tokens = _WORD.findall(t)
    for run in _HANGUL.findall(t):
        tokens += [run] if len(run) == 1 else [run[i:i + 2] for i in range(len(run) - 1)]
    return tokens


@dataclass(frozen=True)
class Chunk:
    doc_id: str
    title: str
    heading: str
    text: str
    status: str = "current"


def _frontmatter(raw: str) -> tuple[dict, str]:
    if raw.startswith("---"):
        _, head, body = raw.split("---", 2)
        meta = {}
        for line in head.strip().splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
        return meta, body
    return {}, raw


def chunk_document(path: Path) -> list[Chunk]:
    meta, body = _frontmatter(path.read_text(encoding="utf-8"))
    doc_id, title = meta.get("doc_id", path.stem), meta.get("title", path.stem)
    chunks: list[Chunk] = []
    h2, heading, buf = "", "", []

    def flush():
        text = "\n".join(buf).strip()
        if text:
            chunks.append(Chunk(doc_id, title, heading or title, text))

    for line in body.splitlines():
        if line.startswith("## ") or line.startswith("### "):
            flush()
            buf = []
            if line.startswith("## "):
                h2 = line[3:].strip()
                heading = h2
            else:
                heading = f"{h2} > {line[4:].strip()}" if h2 else line[4:].strip()
        elif line.startswith("# "):
            continue
        else:
            buf.append(line)
    flush()
    return chunks


_META = re.compile(r"^([a-z_]+):\s*(.*)$")
_PDF_HEADING = re.compile(r"^\d+\.\s+\S.{0,40}$")


def _header_meta(lines: list[str]) -> tuple[dict, list[str]]:
    """맨 앞의 'key: value' 줄들을 메타로 읽는다 (pdf·txt 공용)."""
    meta, i = {}, 0
    while i < len(lines) and (m := _META.match(lines[i].strip())):
        meta[m.group(1)] = m.group(2).strip()
        i += 1
    return meta, lines[i:]


def _status(meta: dict) -> str:
    if meta.get("status", "").startswith("superseded"):
        return "superseded"
    return "memo" if meta.get("category") == "memo" else "current"


def chunk_pdf(path: Path) -> list[Chunk]:
    from pypdf import PdfReader
    text = "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
    meta, lines = _header_meta(text.splitlines())
    doc_id, title, status = meta.get("doc_id", path.stem), meta.get("title", path.stem), _status(meta)
    if meta.get("revision"):
        title = f"{title} Rev {meta['revision']}"
    chunks, heading, buf = [], title, []
    for line in lines:
        line = line.strip()
        if _PDF_HEADING.match(line) and not line.endswith("다."):
            if buf:
                chunks.append(Chunk(doc_id, title, heading, " ".join(buf), status))
            heading, buf = line, []
        elif line:
            buf.append(line)
    if buf:
        chunks.append(Chunk(doc_id, title, heading, " ".join(buf), status))
    return chunks


def chunk_txt(path: Path) -> list[Chunk]:
    meta, lines = _header_meta(path.read_text(encoding="utf-8").splitlines())
    doc_id, title, status = meta.get("doc_id", path.stem), meta.get("title", path.stem), _status(meta)
    chunks, heading, buf = [], title, []
    for line in lines + ["=== "]:
        if line.startswith("=== "):
            if "\n".join(buf).strip():
                chunks.append(Chunk(doc_id, title, heading, "\n".join(buf).strip(), status))
            heading, buf = line[4:].strip(), []
        else:
            buf.append(line)
    return chunks


_LOADERS = {".md": chunk_document, ".pdf": chunk_pdf, ".txt": chunk_txt}
# 구판·비공식 메모는 남겨 두되 공식 최신 문서보다 뒤로
STATUS_WEIGHT = {"current": 1.0, "memo": 0.6, "superseded": 0.5}
STATUS_MARK = {
    "superseded": " [구판 — 대체됨, 최신판 기준을 따를 것]",
    "memo": " [비공식 메모 — 추측·잡담 섞임, 사실은 데이터로 확인할 것]",
}


class DocIndex:
    def __init__(self, chunks: list[Chunk]):
        self.chunks = chunks
        self.bm25 = BM25Okapi([tokenize(f"{c.title} {c.heading} {c.text}") for c in chunks])

    def search(self, query: str, k: int = 3) -> list[tuple[Chunk, float]]:
        scores = self.bm25.get_scores(tokenize(expand_query(query)))
        scores = [s * STATUS_WEIGHT[c.status] for c, s in zip(self.chunks, scores)]
        ranked = sorted(range(len(self.chunks)), key=lambda i: scores[i], reverse=True)
        return [(self.chunks[i], float(scores[i])) for i in ranked[:k] if scores[i] > 0]


@lru_cache(maxsize=1)
def get_index() -> DocIndex:
    docs_dir = get_settings().mock_data_dir / "rag_docs"
    paths = sorted(p for p in docs_dir.iterdir() if p.suffix in _LOADERS)
    chunks = [c for p in paths for c in _LOADERS[p.suffix](p)]
    return DocIndex(chunks)


def search_text(query: str, k: int = 3, max_chars: int = 900) -> str:
    """LLM용 결과 문자열. 근거로 쓸 때 [doc_id] 인용을 요구한다."""
    hits = get_index().search(query, k)
    if not hits:
        return "관련 문서를 찾지 못했다. 다른 키워드로 검색하라."
    parts = []
    for c, score in hits:
        body = c.text if len(c.text) <= max_chars else c.text[:max_chars] + " …"
        mark = STATUS_MARK.get(c.status, "")
        parts.append(f"[{c.doc_id}] {c.title} — {c.heading} (score {score:.1f}){mark}\n{body}")
    return "\n\n".join(parts) + "\n\n(근거로 쓰면 [doc_id]를 함께 적을 것)"
