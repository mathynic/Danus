# danus/integrations — arXiv theorem search & primary-source paper inspection

Thin, swappable read-only adapters over external literature sources:
- `matlas.py`: stdlib-only client for **Matlas** arXiv theorem search, returning
  verbatim, as-published arXiv theorem/lemma/definition statements with explicit
  `status` (`ok` | `no_match` | `unavailable` | `rate_limited` | `error`).
- `paper.py`: bounded, SSRF-guarded primary-source reader (`read_paper`) for
  arXiv LaTeX (`e-print`) → HTML → PDF, remote PDF/HTML URLs, and workspace-local
  `.pdf`/`.tex`/`.txt`/`.md`/`.html` files, using `pdfminer.six` (with `pdftotext`
  fallback) and explicit PDF transcription-quality checks (`unreadable_pdf` on
  scanned or corrupted-CMap PDFs).

```
danus/integrations/
  matlas.py       search(query, num_results=10, timeout=30) -> {status, query, count, results, endpoint[, error, hint]}
  paper.py        read_paper(arxiv_id|url|local_path, query?, offset?, max_chars?) -> {status, source_kind, untrusted, text, ...}
  __init__.py     re-exports search + RESULT_FIELDS + read_paper
  tests/test_integrations.py
```

## Contract

- `search(...)` **never raises** — on any failure it returns the same envelope with
  `status` (`unavailable`/`rate_limited`/`error`), `results: []`, and an `error` key.
- Each Matlas result is normalized to exactly `("title", "theorem", "arxiv_id",
  "theorem_id")`, all coerced to `str`.
- `read_paper(...)` **never raises**, always marks `untrusted: True`, rejects
  private/loopback URLs (SSRF guard) and local paths outside workspace roots, and
  surfaces scanned/corrupted PDFs as `status="unreadable_pdf"` rather than
  returning garbled binary or pretending the theorem does not exist.

## Exposed as

The gateway wraps them as the read-only MCP tools `search_arxiv_theorems` and
`read_paper_source` — exposed to **all three** roles (worker/main/verifier) for
literature grounding and citation verification.

## Known limitation (cross-module)

It returns theorem **statements**, not bibliographic metadata (authors/venue/year).
The write-paper reference verifier therefore uses the returned `arxiv_id` + a web
lookup for metadata. Keep this in mind if adding a citation-grounding consumer.

## Tests

`python -m pytest danus/integrations/` (offline; the HTTP call is mocked).
