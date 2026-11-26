---
name: rag-doc-add
description: RAG 문서(md·pdf·txt)를 추가하거나 개정판을 넣을 때 쓴다. "문서 추가", "매뉴얼 넣어줘", "메모 추가", "정책 개정", "검색이 엉뚱한 문서를 찾는다" 같은 요청.
---

# RAG 문서 추가 · 개정

색인 코드는 `rag/index.py`. 문서는 `mock_data/rag_docs/` 에 두면 자동으로 읽힌다(.md · .pdf · .txt).

## 1. 형식별 규칙
| 형식 | 머리말 | 청크 단위 |
|---|---|---|
| md | `---` frontmatter (`doc_id`, `title`, `revision`, `updated`) | `## ` / `### ` 헤딩 |
| pdf | 첫 페이지 맨 앞 줄들 `key: value` (`doc_id`, `title`, `revision`, `updated`, `status`) | `1. 제목` 형식 줄 |
| txt | 맨 앞 줄들 `key: value` (+ `category: memo` 이면 비공식 메모) | `=== ` 로 시작하는 줄 |

- `doc_id` 는 `[A-Z]{2,4}-[A-Z]{2,5}-\d{3}` 형식이어야 분석 agent가 근거로 잡는다 (예: `MAN-ETCH-002`).
- `title` 에 `—`(em dash)를 쓰지 않는다. 검색 결과 `[doc_id] 제목 — 헤딩` 의 구분자와 겹친다.
- 모든 내용은 가상(실제 회사·사람·설비 번호 금지).

## 2. pdf 넣기
- pdf 파일을 `mock_data/rag_docs/` 에 그대로 넣는다. 텍스트가 추출되는 pdf여야 한다(스캔 이미지 X).
- 첫 페이지 맨 앞에 머리말 줄, 본문 헤딩은 `1. 제목` 형식이어야 청크가 나뉜다.

## 3. 개정판
- 새 판을 넣으면 옛 판은 지우지 말고 `status: superseded (Rev X 로 대체됨)` 로 남긴다 → 점수 0.5배 + `[구판 — 대체됨]` 표시.
- 같은 `doc_id` 를 유지하고 `revision` 만 바꾼다.

## 4. 확인 (꼭)
```powershell
.venv\Scripts\python -m pytest -q tests/analysis_agent/test_rag.py
```
- 새 문서가 기존 질의의 1위를 뺏으면 테스트가 깨진다. **테스트를 무조건 고치지 말고** 새 1위가 정답으로 맞는지 먼저 본다.
  맞으면 허용 목록에 추가, 메모·구판이 공식 문서를 이기면 `STATUS_WEIGHT` 를 조정한다.
- 바꾼 내용과 이유는 `docs/bug_log.md` 또는 개선 기록지에 남긴다.
