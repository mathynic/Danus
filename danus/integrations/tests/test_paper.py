"""Offline unit tests for danus.integrations.paper (read_paper_source).

Exercises arXiv e-print (tar.gz / gzip / PDF-only) -> HTML -> PDF fallback,
real pdfminer.six extraction on a minimal generated PDF, scanned/corrupted-CMap
PDF quality detection, SSRF/redirect guards, workspace-scoped local reads,
and query/pagination excerpting without any network access.
"""

from __future__ import annotations

import gzip
import io
import socket
import tarfile
import tempfile
import urllib.error
from pathlib import Path
from typing import Dict, Tuple

from danus.integrations import paper


def _public_resolver(host, port, type=0):  # noqa: A002, ANN001
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def _private_resolver(host, port, type=0):  # noqa: A002, ANN001
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]


class _FakeHeaders(dict):
    def get(self, key, default=None):  # noqa: ANN001
        for k, v in self.items():
            if k.lower() == key.lower():
                return v
        return default


class _FakeResponse:
    def __init__(self, body: bytes, status: int = 200, headers: Dict[str, str] | None = None):
        self._buf = io.BytesIO(body)
        self.status = status
        self.headers = _FakeHeaders(headers or {})

    def getcode(self) -> int:
        return self.status

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):  # noqa: ANN002
        return False


class _FakeOpener:
    """Routes URL -> (status, content_type, body[, headers]) offline."""

    def __init__(self, routes: Dict[str, Tuple[int, str, bytes] | Tuple[int, str, bytes, Dict[str, str]]]):
        self.routes = routes
        self.requested: list[str] = []

    def open(self, req, timeout=None):  # noqa: ANN001
        url = req.full_url
        self.requested.append(url)
        entry = self.routes.get(url)
        if entry is None:
            raise urllib.error.HTTPError(url, 404, "Not Found", _FakeHeaders(), None)
        if len(entry) == 3:
            code, ctype, body = entry
            extra_headers: Dict[str, str] = {}
        else:
            code, ctype, body, extra_headers = entry
        headers = {"Content-Type": ctype, **extra_headers}
        if code >= 400:
            raise urllib.error.HTTPError(url, code, f"HTTP {code}", _FakeHeaders(headers), None)
        return _FakeResponse(body, status=code, headers=headers)


def _make_tar_gz(files: Dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _make_minimal_pdf(lines: list[str]) -> bytes:
    """Build a valid single-page PDF with Helvetica text streams (no external deps)."""
    escaped = []
    y = 740
    for line in lines:
        safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        escaped.append(f"BT /F1 12 Tf 72 {y} Td ({safe}) Tj ET")
        y -= 18
    stream = "\n".join(escaped).encode("latin-1")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"\nendstream\nendobj\n"
        ),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


def test_arxiv_id_normalization_and_url_extraction():
    assert paper.normalize_arxiv_id("2208.03830") == "2208.03830"
    assert paper.normalize_arxiv_id("arXiv:0709.2868v2") == "0709.2868v2"
    assert paper.normalize_arxiv_id("math/0501234") == "math/0501234"
    assert paper.normalize_arxiv_id("not-an-id/../etc") is None
    assert paper.extract_arxiv_id_from_url("https://arxiv.org/abs/2208.03830v1") == "2208.03830v1"
    assert paper.extract_arxiv_id_from_url("https://arxiv.org/pdf/0709.2868.pdf") == "0709.2868"
    assert paper.extract_arxiv_id_from_url("https://ar5iv.labs.arxiv.org/html/2208.03830") == "2208.03830"
    assert paper.extract_arxiv_id_from_url("https://personal.math.ubc.ca/~bennett/B-Crelle2.pdf") is None


def test_arxiv_prefers_verbatim_latex_eprint_and_handles_query():
    main_tex = (
        "\\documentclass{amsart}\n\\begin{document}\n"
        "\\begin{definition} A tuple $(a,b,n)$ is admissible if $ab\\neq 0$ and $n\\ge 3$. \\end{definition}\n"
        "\\begin{theorem}[Theorem 1.1] For every admissible $(a,b,n)$, $|ax^n - by^n| = 1$ "
        "has at most one solution in positive integers $(x,y)$. \\end{theorem}\n"
        "\\end{document}\n"
    ).encode("utf-8")
    archive = _make_tar_gz({
        "../evil.tex": b"should be ignored",
        "appendix.tex": b"\\section{Appendix} extra remarks.",
        "main.tex": main_tex,
    })
    opener = _FakeOpener({
        "https://arxiv.org/e-print/2208.03830": (200, "application/x-eprint-tar", archive),
    })
    out = paper.read_paper(
        arxiv_id="arXiv:2208.03830",
        query="Theorem 1.1",
        resolver=_public_resolver,
        opener=opener,
    )
    assert out["status"] == "ok"
    assert out["source_kind"] == "arxiv_tex"
    assert out["transcription_quality"] == "verbatim_tex"
    assert out["untrusted"] is True
    assert out["query_matched"] is True
    assert "admissible" in out["text"] and "|ax^n - by^n| = 1" in out["text"]
    assert "should be ignored" not in out["text"]
    assert opener.requested == ["https://arxiv.org/e-print/2208.03830"]


def test_arxiv_url_auto_upgrades_to_latex_and_single_gzip_works():
    single_tex = gzip.compress(
        b"\\documentclass{article}\\begin{document}\\begin{theorem}Dirichlet primes.\\end{theorem}\\end{document}"
    )
    opener = _FakeOpener({
        "https://arxiv.org/e-print/0709.2868": (200, "application/x-gzip", single_tex),
    })
    out = paper.read_paper(
        url="https://arxiv.org/pdf/0709.2868.pdf",
        resolver=_public_resolver,
        opener=opener,
    )
    assert out["status"] == "ok"
    assert out["source_kind"] == "arxiv_tex"
    assert "Dirichlet primes." in out["text"]


def test_arxiv_falls_back_to_html_preserving_math_alttext():
    html_body = (
        "<!doctype html><html><body><article><h1>Main Paper</h1>"
        "<p>Let <math alttext='\\sigma_3(n) = \\sum_{d|n} d^3'><mi>s</mi></math> be the divisor sum. "
        "Theorem 2.1 states that for every prime p and a &gt;= 2, no perfect cube occurs, "
        "with full hypotheses stated explicitly in this paragraph for verification purposes.</p>"
        "</article></body></html>"
    ).encode("utf-8")
    opener = _FakeOpener({
        "https://arxiv.org/e-print/2601.00001": (404, "text/plain", b"not found"),
        "https://arxiv.org/html/2601.00001": (200, "text/html; charset=utf-8", html_body),
    })
    out = paper.read_paper(
        arxiv_id="2601.00001",
        query="Theorem 2.1",
        resolver=_public_resolver,
        opener=opener,
    )
    assert out["status"] == "ok"
    assert out["source_kind"] == "arxiv_html"
    assert out["transcription_quality"] == "html_text"
    assert "$\\sigma_3(n) = \\sum_{d|n} d^3$" in out["text"]


def test_remote_pdf_url_extracts_real_pdf_text():
    pdf_bytes = _make_minimal_pdf([
        "Theorem 1.1 (Bennett). Let a, b, and n be nonzero integers with n >= 3.",
        "Then the Diophantine equation |a x^n - b y^n| = 1 has at most one solution",
        "in positive integers x and y. Definitions and hypotheses are explicit here.",
    ])
    opener = _FakeOpener({
        "https://example.org/papers/bennett.pdf": (200, "application/pdf", pdf_bytes),
    })
    out = paper.read_paper(
        url="https://example.org/papers/bennett.pdf",
        query="Theorem 1.1",
        resolver=_public_resolver,
        opener=opener,
    )
    assert out["status"] == "ok"
    assert out["source_kind"] == "url_pdf"
    assert out["transcription_quality"] == "pdf_text"
    assert "Bennett" in out["text"] and "at most one solution" in out["text"]


def test_scanned_and_corrupted_pdfs_surface_unreadable_pdf_not_silent_garbage():
    blank_pdf = _make_minimal_pdf([""])
    res_blank = paper.extract_pdf_text(blank_pdf)
    assert res_blank["ok"] is False
    assert res_blank["status"] == "unreadable_pdf"
    assert res_blank["transcription_quality"] == "empty_or_scanned"

    corrupted_text = " ".join(f"(cid:{i})" for i in range(1, 50)) + " Theorem 1"
    quality, warning = paper.assess_pdf_transcription(corrupted_text, page_count=1)
    assert quality == "corrupted_encoding" and warning

    mild_text = "Theorem 1.1 states that for all positive integers x and y (cid:12) (cid:13) (cid:14) the bound holds."
    quality2, warning2 = paper.assess_pdf_transcription(mild_text, page_count=1)
    assert quality2 == "degraded" and warning2


def test_ssrf_and_redirect_guards_block_private_targets():
    for bad_url in (
        "http://127.0.0.1:8091/health",
        "http://localhost/secret",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "https://user:pass@example.org/paper.pdf",
    ):
        out = paper.read_paper(url=bad_url, resolver=_public_resolver)
        assert out["status"] == "error" and out["text"] == ""

    # Domain resolving to loopback must be blocked before fetching.
    out_dns = paper.read_paper(url="https://internal.example.org/paper.pdf", resolver=_private_resolver)
    assert out_dns["status"] == "error" and "forbidden_private_address" in out_dns["error"]

    # Redirect from public host to loopback must be blocked on the redirect hop.
    opener = _FakeOpener({
        "https://example.org/redirect": (
            302, "text/plain", b"", {"Location": "http://127.0.0.1:8091/verify"},
        ),
    })
    out_redir = paper.read_paper(url="https://example.org/redirect", resolver=_public_resolver, opener=opener)
    assert out_redir["status"] == "error" and "forbidden_private_address" in out_redir["error"]


def test_local_pdf_and_workspace_boundary_enforcement():
    with tempfile.TemporaryDirectory() as allowed, tempfile.TemporaryDirectory() as outside:
        pdf_path = Path(allowed) / "local_paper.pdf"
        pdf_path.write_bytes(_make_minimal_pdf([
            "Proposition 3.4: Every prime p congruent to 1 mod 3 admits a noncube residue.",
            "This proof is completely self-contained and verified for local PDF testing.",
        ]))
        out = paper.read_paper(
            local_path=str(pdf_path),
            query="Proposition 3.4",
            allowed_roots=[Path(allowed)],
        )
        assert out["status"] == "ok"
        assert out["source_kind"] == "local_pdf"
        assert "Proposition 3.4" in out["text"]

        # File outside allowed roots is rejected.
        secret_path = Path(outside) / "other.tex"
        secret_path.write_text("secret", encoding="utf-8")
        out_outside = paper.read_paper(
            local_path=str(secret_path),
            allowed_roots=[Path(allowed)],
        )
        assert out_outside["status"] == "error"
        assert "outside allowed workspace roots" in out_outside["error"]

        # Unsupported extension is rejected cleanly.
        bin_path = Path(allowed) / "blob.bin"
        bin_path.write_bytes(b"\x00\x01\x02")
        out_bin = paper.read_paper(local_path=str(bin_path), allowed_roots=[Path(allowed)])
        assert out_bin["status"] == "unsupported_format"


def test_locator_validation_and_pagination():
    assert paper.read_paper()["status"] == "error"
    assert paper.read_paper(arxiv_id="2208.03830", url="https://example.org/a.pdf")["status"] == "error"

    with tempfile.TemporaryDirectory() as allowed:
        long_tex = Path(allowed) / "long.tex"
        long_tex.write_text("A" * 1200 + "B" * 1200, encoding="utf-8")
        page1 = paper.read_paper(local_path=str(long_tex), offset=0, max_chars=1000, allowed_roots=[Path(allowed)])
        assert page1["status"] == "ok"
        assert page1["returned_chars"] == 1000
        assert page1["next_offset"] == 1000
        page2 = paper.read_paper(local_path=str(long_tex), offset=1000, max_chars=2000, allowed_roots=[Path(allowed)])
        assert page2["status"] == "ok"
        assert page2["next_offset"] is None
        assert page2["text"].startswith("A" * 200 + "B")
