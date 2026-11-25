"""Bounded, read-only primary-source paper inspection for Danus agents.

Provides high-fidelity mathematical text extraction so verifiers, workers, and
reference verifiers can inspect cited theorems and their surrounding paper
definitions directly instead of stopping at short search snippets or feeding
raw binary PDF bytes into a text reader.

Source fidelity priority for arXiv papers:
  1. LaTeX source (`arxiv.org/e-print/<id>`) — preserves exact TeX math
     (subscripts, quantifiers, theorem environments, and preceding definitions).
  2. arXiv HTML (`arxiv.org/html/<id>`) — preserves MathML TeX annotations.
  3. arXiv PDF (`arxiv.org/pdf/<id>.pdf`) — bounded text extraction with
     explicit transcription-quality diagnostics.

Also supports bounded direct HTTP(S) inspection of non-arXiv PDF/HTML/text
paper URLs (with SSRF guards and redirect validation) and workspace-scoped
local `.pdf`/`.tex`/`.txt`/`.md`/`.html` files.

Never raises on external/transcription failures: returns a structured envelope
with ``status`` and ``untrusted: True`` so callers can distinguish verified
primary text from operational/transcription failures (``unavailable``,
``unreadable_pdf``, ``unsupported_format``, ``error``).
"""

from __future__ import annotations

import gzip
import html as html_lib
from html.parser import HTMLParser
import io
import ipaddress
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

_USER_AGENT = "danus/1.0 (+https://frenzymath.com)"
_DEFAULT_TIMEOUT = 30
_DEFAULT_MAX_CHARS = 12_000
_MIN_MAX_CHARS = 500
_MAX_MAX_CHARS = 24_000
_MAX_DOWNLOAD_BYTES = 15 * 1024 * 1024  # 15 MiB remote cap
_MAX_LOCAL_BYTES = 25 * 1024 * 1024     # 25 MiB local cap
_MAX_EXTRACTED_TEX_BYTES = 4 * 1024 * 1024
_MAX_PDF_PAGES = 120
_MAX_REDIRECTS = 5
_MAX_QUERY_MATCHES = 5

_ARXIV_ID_RE = re.compile(
    r"^(?:arXiv:)?(?P<id>(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?)$",
    re.IGNORECASE,
)
_ARXIV_URL_ID_RE = re.compile(
    r"^/(?:abs|pdf|html|e-print|src)/(?P<id>(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?)(?:\.pdf|\.html)?/?$",
    re.IGNORECASE,
)
_ARXIV_HOSTS = frozenset({"arxiv.org", "www.arxiv.org", "export.arxiv.org", "ar5iv.labs.arxiv.org"})
_ALLOWED_LOCAL_SUFFIXES = frozenset({".pdf", ".tex", ".txt", ".md", ".html", ".htm"})
_CID_RE = re.compile(r"\(cid:\d+\)")
_THEOREM_HEADING_RE = re.compile(
    r"(?:\\begin\{(?:theorem|lemma|proposition|corollary|definition|claim|remark)\}"
    r"|\b(?:Theorem|Lemma|Proposition|Corollary|Definition|Claim)\s+\d+(?:\.\d+)*)",
    re.IGNORECASE,
)


def normalize_arxiv_id(raw: Optional[str]) -> Optional[str]:
    """Return canonical arXiv identifier (without ``arXiv:`` prefix) or ``None``."""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    m = _ARXIV_ID_RE.match(text)
    if not m:
        return None
    return m.group("id")


def extract_arxiv_id_from_url(url: Optional[str]) -> Optional[str]:
    """Extract a canonical arXiv id if ``url`` points at an arXiv/ar5iv paper."""
    if not url or not isinstance(url, str):
        return None
    try:
        parsed = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https"):
        return None
    host = (parsed.hostname or "").lower()
    if host not in _ARXIV_HOSTS:
        return None
    m = _ARXIV_URL_ID_RE.match(parsed.path or "")
    return m.group("id") if m else None


def _base_envelope(
    *,
    status: str,
    source_kind: str = "",
    source_url: str = "",
    arxiv_id: Optional[str] = None,
    error: Optional[str] = None,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "status": status,
        "source_kind": source_kind,
        "source_url": source_url,
        "untrusted": True,
        "text": "",
    }
    if arxiv_id:
        out["arxiv_id"] = arxiv_id
    if error:
        out["error"] = error
    return out


# --------------------------------------------------------------------------- #
# SSRF-guarded bounded HTTP fetch                                             #
# --------------------------------------------------------------------------- #

def _is_forbidden_ip(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def _validate_remote_url(
    url: str,
    *,
    resolver: Callable[..., Any] = socket.getaddrinfo,
) -> Optional[str]:
    """Return an error reason if ``url`` is unsafe to fetch, else ``None``."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return "invalid_url"
    if parsed.scheme not in ("http", "https"):
        return "unsupported_scheme"
    if parsed.username or parsed.password:
        return "credentials_in_url_forbidden"
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return "missing_host"
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local") or host.endswith(".internal"):
        return "forbidden_host"
    try:
        ipaddress.ip_address(host)
    except ValueError:
        try:
            infos = resolver(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except OSError as exc:
            return f"dns_error: {exc}"
        if not infos:
            return "dns_no_records"
        for info in infos:
            sockaddr = info[4]
            if sockaddr and _is_forbidden_ip(sockaddr[0]):
                return "forbidden_private_address"
    else:
        if _is_forbidden_ip(host):
            return "forbidden_private_address"
    return None


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _http_fetch(
    url: str,
    *,
    timeout: int = _DEFAULT_TIMEOUT,
    max_bytes: int = _MAX_DOWNLOAD_BYTES,
    resolver: Callable[..., Any] = socket.getaddrinfo,
    opener: Optional[Any] = None,
) -> Tuple[Optional[bytes], Dict[str, Any]]:
    """Fetch ``url`` with manual validated redirects and a strict byte cap.

    Returns ``(body_bytes, meta)`` on HTTP 200, or ``(None, error_meta)`` on
    failure. ``opener`` may be injected by tests to stay strictly offline.
    """
    current = url
    http_opener = opener or urllib.request.build_opener(_NoRedirectHandler())
    for _ in range(_MAX_REDIRECTS + 1):
        err = _validate_remote_url(current, resolver=resolver)
        if err:
            status = "unavailable" if err.startswith("dns_error") else "error"
            return None, {"status": status, "error": err, "final_url": current}
        req = urllib.request.Request(
            current,
            method="GET",
            headers={
                "User-Agent": _USER_AGENT,
                "Accept": "*/*",
            },
        )
        try:
            with http_opener.open(req, timeout=timeout) as resp:
                code = getattr(resp, "status", None) or resp.getcode() or 200
                headers = resp.headers
                if code in (301, 302, 303, 307, 308):
                    location = headers.get("Location") if headers else None
                    if not location:
                        return None, {"status": "unavailable", "error": f"http_{code}_missing_location", "final_url": current}
                    current = urllib.parse.urljoin(current, location)
                    continue
                if code == 429:
                    return None, {"status": "rate_limited", "error": "http_429", "final_url": current}
                if code == 404:
                    return None, {"status": "not_found", "error": "http_404", "final_url": current}
                if code >= 500:
                    return None, {"status": "unavailable", "error": f"http_{code}", "final_url": current}
                if code >= 400:
                    return None, {"status": "unavailable", "error": f"http_{code}", "final_url": current}
                cl = headers.get("Content-Length") if headers else None
                if cl and cl.isdigit() and int(cl) > max_bytes:
                    return None, {"status": "error", "error": f"response_too_large ({cl} bytes > {max_bytes})", "final_url": current}
                chunks: List[bytes] = []
                total = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        return None, {"status": "error", "error": f"response_too_large (exceeded {max_bytes} bytes)", "final_url": current}
                    chunks.append(chunk)
                content_type = (headers.get("Content-Type") or "") if headers else ""
                return b"".join(chunks), {
                    "status": "ok",
                    "final_url": current,
                    "content_type": content_type.split(";")[0].strip().lower(),
                }
        except urllib.error.HTTPError as exc:
            code = exc.code
            if code in (301, 302, 303, 307, 308):
                location = exc.headers.get("Location") if exc.headers else None
                exc.close()
                if not location:
                    return None, {"status": "unavailable", "error": f"http_{code}_missing_location", "final_url": current}
                current = urllib.parse.urljoin(current, location)
                continue
            exc.close()
            if code == 429:
                return None, {"status": "rate_limited", "error": "http_429", "final_url": current}
            if code == 404:
                return None, {"status": "not_found", "error": "http_404", "final_url": current}
            return None, {"status": "unavailable", "error": f"http_{code}: {exc.reason}", "final_url": current}
        except urllib.error.URLError as exc:
            return None, {"status": "unavailable", "error": f"network: {exc.reason}", "final_url": current}
        except TimeoutError as exc:
            return None, {"status": "unavailable", "error": f"timeout: {exc}", "final_url": current}
        except OSError as exc:
            return None, {"status": "unavailable", "error": f"io_error: {exc}", "final_url": current}
    return None, {"status": "unavailable", "error": "too_many_redirects", "final_url": current}


# --------------------------------------------------------------------------- #
# Format extractors: TeX/tar, HTML+MathML, PDF (pdfminer.six + pdftotext)     #
# --------------------------------------------------------------------------- #

def _decode_text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="replace")


def _extract_arxiv_eprint_tex(raw: bytes) -> Tuple[Optional[str], Optional[bytes], str]:
    """Inspect arXiv ``e-print`` bytes.

    Returns ``(tex_text, pdf_bytes, note)``. Exactly one of ``tex_text`` or
    ``pdf_bytes`` is non-None on success.
    """
    if raw.startswith(b"%PDF-"):
        return None, raw, "e-print is PDF-only (no LaTeX source uploaded)"

    # Try tar / tar.gz / tar.bz2 / tar.xz in memory.
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tf:
            tex_files: List[Tuple[str, str]] = []
            total_bytes = 0
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                raw_name = member.name
                if not raw_name or raw_name.startswith(("/", "\\")) or ".." in Path(raw_name.replace("\\", "/")).parts:
                    continue
                name = raw_name
                while name.startswith("./"):
                    name = name[2:]
                if not name:
                    continue
                if not name.lower().endswith((".tex", ".ltx", ".bbl")):
                    continue
                if member.size > _MAX_EXTRACTED_TEX_BYTES:
                    continue
                extracted = tf.extractfile(member)
                if extracted is None:
                    continue
                data = extracted.read(_MAX_EXTRACTED_TEX_BYTES - total_bytes + 1)
                if total_bytes + len(data) > _MAX_EXTRACTED_TEX_BYTES:
                    data = data[: max(0, _MAX_EXTRACTED_TEX_BYTES - total_bytes)]
                total_bytes += len(data)
                tex_files.append((name, _decode_text(data)))
                if total_bytes >= _MAX_EXTRACTED_TEX_BYTES:
                    break
            if tex_files:
                def _sort_key(item: Tuple[str, str]) -> Tuple[int, int, str]:
                    fname, body = item
                    is_bbl = 1 if fname.lower().endswith(".bbl") else 0
                    is_main = 0 if ("\\documentclass" in body or "\\begin{document}" in body) else 1
                    return (is_bbl, is_main, fname.lower())

                tex_files.sort(key=_sort_key)
                combined = "\n\n".join(
                    f"=== FILE: {fname} ===\n{body}" for fname, body in tex_files
                )
                return combined, None, f"extracted {len(tex_files)} LaTeX source file(s)"
    except (tarfile.TarError, EOFError, OSError):
        pass

    # Try single gzipped .tex file (common for older arXiv submissions).
    if raw[:2] == b"\x1f\x8b":
        try:
            unzipped = gzip.decompress(raw)
            if unzipped.startswith(b"%PDF-"):
                return None, unzipped, "gzipped e-print is PDF-only"
            text = _decode_text(unzipped[:_MAX_EXTRACTED_TEX_BYTES])
            if "\\documentclass" in text or "\\begin{" in text or "\\section" in text or len(text.strip()) > 100:
                return text, None, "extracted single gzipped LaTeX source"
        except (OSError, EOFError, ValueError):
            pass

    # Plain uncompressed .tex source.
    sample = _decode_text(raw[:_MAX_EXTRACTED_TEX_BYTES])
    if "\\documentclass" in sample or "\\begin{document}" in sample or "\\begin{theorem}" in sample:
        return sample, None, "plain LaTeX source"

    return None, None, "unrecognized e-print archive format"


class _MathHTMLParser(HTMLParser):
    """Lightweight HTML-to-text extractor that preserves TeX math annotations."""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "nav", "header", "footer"})
    _BLOCK_TAGS = frozenset({
        "p", "div", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6",
        "li", "tr", "blockquote", "pre", "br", "hr",
    })

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: List[str] = []
        self._skip_depth = 0
        self._in_math_with_alt = 0
        self._in_tex_annotation = False

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "math":
            alt = attr_map.get("alttext", "").strip()
            if alt:
                self._chunks.append(f" ${alt}$ ")
                self._in_math_with_alt += 1
                return
        if self._in_math_with_alt:
            if t == "annotation" and "tex" in attr_map.get("encoding", "").lower():
                self._in_tex_annotation = True
            return
        if t in self._BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if t == "math" and self._in_math_with_alt > 0:
            self._in_math_with_alt -= 1
            return
        if t == "annotation" and self._in_tex_annotation:
            self._in_tex_annotation = False
            return
        if t in self._BLOCK_TAGS and not self._in_math_with_alt:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth or self._in_math_with_alt:
            return
        if data:
            self._chunks.append(data)

    def get_text(self) -> str:
        raw = html_lib.unescape("".join(self._chunks))
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines()]
        collapsed: List[str] = []
        blank = False
        for line in lines:
            if not line:
                if not blank and collapsed:
                    collapsed.append("")
                blank = True
            else:
                collapsed.append(line)
                blank = False
        return "\n".join(collapsed).strip()


def _extract_html_text(raw: bytes) -> str:
    parser = _MathHTMLParser()
    parser.feed(_decode_text(raw[:_MAX_EXTRACTED_TEX_BYTES]))
    parser.close()
    return parser.get_text()


def _extract_pdf_with_pdfminer(raw: bytes, max_pages: int = _MAX_PDF_PAGES) -> Tuple[str, int]:
    from pdfminer.high_level import extract_text_to_fp
    from pdfminer.layout import LAParams
    from pdfminer.pdfpage import PDFPage

    stream = io.BytesIO(raw)
    total_pages = 0
    pages_text: List[str] = []
    laparams = LAParams()

    for page_index, _page in enumerate(PDFPage.get_pages(stream, check_extractable=False)):
        total_pages += 1
        if page_index >= max_pages:
            continue
        out = io.StringIO()
        page_stream = io.BytesIO(raw)
        extract_text_to_fp(
            page_stream,
            out,
            laparams=laparams,
            page_numbers={page_index},
            output_type="text",
            codec="utf-8",
        )
        page_body = out.getvalue().strip()
        if page_body:
            pages_text.append(f"--- Page {page_index + 1} ---\n{page_body}")
    return "\n\n".join(pages_text), total_pages


def _extract_pdf_with_pdftotext(raw: bytes) -> Optional[str]:
    binary = shutil.which("pdftotext") or shutil.which("pdftotext.exe")
    if not binary:
        return None
    with tempfile.TemporaryDirectory(prefix="danus-pdf-") as tmp:
        pdf_path = Path(tmp) / "paper.pdf"
        pdf_path.write_bytes(raw)
        try:
            cp = subprocess.run(
                [binary, "-layout", str(pdf_path), "-"],
                capture_output=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if cp.returncode != 0:
            return None
        return _decode_text(cp.stdout)


def assess_pdf_transcription(text: str, page_count: int = 1) -> Tuple[str, Optional[str]]:
    """Classify PDF text quality so scanned/corrupted math PDFs fail honestly.

    Returns ``(quality, warning_or_None)`` where ``quality`` is one of:
      - ``pdf_text``           — clean readable text layer
      - ``degraded``           — readable text present, but some font glyphs
                                 (e.g. ``(cid:...)`` or replacement chars) degraded
      - ``empty_or_scanned``   — essentially no extractable text layer
      - ``corrupted_encoding`` — severe CMap/Type3 glyph corruption
    """
    stripped = (text or "").strip()
    pages = max(1, page_count)
    # Remove page markers before measuring actual content density.
    body = re.sub(r"^--- Page \d+ ---$", "", stripped, flags=re.MULTILINE).strip()
    alnum = sum(1 for ch in body if ch.isalnum())
    cid_matches = _CID_RE.findall(body)
    cid_count = len(cid_matches)
    repl_count = body.count("\ufffd")
    total_non_ws = sum(1 for ch in body if not ch.isspace())

    if total_non_ws == 0 or alnum < 40 or (pages >= 2 and alnum / pages < 25):
        return (
            "empty_or_scanned",
            "PDF has no usable text layer (likely scanned images or vector-only glyphs); cannot transcribe text reliably.",
        )

    bad_glyphs = cid_count + repl_count
    token_count = max(1, len(body.split()))
    bad_ratio = bad_glyphs / token_count
    if (cid_count >= 25 and bad_ratio >= 0.15) or (repl_count >= 40 and repl_count / max(1, total_non_ws) >= 0.10):
        return (
            "corrupted_encoding",
            f"PDF text extraction suffers severe font/CMap corruption ({cid_count} cid glyphs, {repl_count} replacement chars); mathematical formulas cannot be transcribed reliably.",
        )

    if cid_count >= 3 or repl_count >= 5:
        return (
            "degraded",
            f"PDF text extraction had minor font-encoding artifacts ({cid_count} cid glyphs, {repl_count} replacement chars); prefer arXiv LaTeX/HTML source if available and verify symbols carefully.",
        )

    return "pdf_text", None


def extract_pdf_text(raw: bytes) -> Dict[str, Any]:
    """Extract text from PDF bytes and classify transcription quality."""
    if not raw.startswith(b"%PDF-"):
        return {
            "ok": False,
            "status": "unsupported_format",
            "transcription_quality": "invalid_pdf",
            "error": "content does not begin with a %PDF- header",
        }

    text = ""
    page_count = 0
    backend = ""
    last_err: Optional[str] = None

    try:
        text, page_count = _extract_pdf_with_pdfminer(raw)
        backend = "pdfminer"
    except Exception as exc:  # noqa: BLE001
        last_err = f"pdfminer failed: {type(exc).__name__}: {exc}"

    # Fall back to pdftotext if pdfminer failed or yielded poor/empty text.
    if not text.strip():
        cli_text = _extract_pdf_with_pdftotext(raw)
        if cli_text and cli_text.strip():
            text = cli_text
            page_count = max(page_count, text.count("\x0c") + 1)
            backend = "pdftotext"
            last_err = None

    if last_err and not text.strip():
        return {
            "ok": False,
            "status": "unreadable_pdf",
            "transcription_quality": "extraction_failed",
            "error": last_err,
        }

    quality, warning = assess_pdf_transcription(text, page_count=page_count or 1)
    if quality in ("empty_or_scanned", "corrupted_encoding"):
        return {
            "ok": False,
            "status": "unreadable_pdf",
            "transcription_quality": quality,
            "extractor": backend,
            "page_count": page_count,
            "error": warning,
        }
    return {
        "ok": True,
        "status": "ok",
        "text": text,
        "transcription_quality": quality,
        "transcription_warning": warning,
        "extractor": backend,
        "page_count": page_count,
    }


# --------------------------------------------------------------------------- #
# Bounded excerpting and theorem-oriented search                              #
# --------------------------------------------------------------------------- #

def _clamp_max_chars(value: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return _DEFAULT_MAX_CHARS
    return max(_MIN_MAX_CHARS, min(_MAX_MAX_CHARS, n))


def _query_tokens(query: str) -> List[str]:
    raw_tokens = re.findall(r"[A-Za-z0-9_]+(?:\.[0-9]+)?", query.lower())
    stop = {"the", "and", "for", "that", "with", "from", "this", "then", "let", "are", "has", "have", "all"}
    tokens = [tok for tok in raw_tokens if len(tok) >= 2 and tok not in stop]
    return tokens or raw_tokens


def _extract_query_excerpts(
    text: str,
    query: str,
    max_chars: int,
    max_matches: int = _MAX_QUERY_MATCHES,
) -> Tuple[List[Dict[str, Any]], str]:
    """Return bounded, non-overlapping context windows matching ``query``."""
    q = query.strip()
    if not q or not text:
        return [], ""

    low = text.lower()
    q_low = q.lower()
    candidate_spans: List[Tuple[float, int, int]] = []

    # 1. Exact case-insensitive substring matches (highest score).
    pos = 0
    while len(candidate_spans) < 25:
        idx = low.find(q_low, pos)
        if idx < 0:
            break
        candidate_spans.append((100.0, idx, idx + len(q_low)))
        pos = idx + max(1, len(q_low))

    # 2. Token-window scoring over ~1200-char overlapping chunks.
    tokens = _query_tokens(q)
    if tokens:
        step = 600
        win = 1200
        for start in range(0, len(low), step):
            chunk = low[start : start + win]
            matched = sum(1 for tok in tokens if tok in chunk)
            if matched == 0:
                continue
            score = (matched / len(tokens)) * 50.0
            if _THEOREM_HEADING_RE.search(text[start : start + win]):
                score += 10.0
            if score >= 20.0 or matched == len(tokens):
                candidate_spans.append((score, start, min(len(text), start + win)))

    if not candidate_spans:
        return [], ""

    candidate_spans.sort(key=lambda item: (-item[0], item[1]))

    # Expand each hit with generous surrounding context so definitions before
    # the theorem statement and hypotheses after it are included.
    before_pad = 1000
    after_pad = 1600
    selected: List[Tuple[int, int, float]] = []
    for score, s, e in candidate_spans:
        ws = max(0, s - before_pad)
        we = min(len(text), e + after_pad)
        # Snap to newline boundaries when close.
        nl_before = text.rfind("\n", max(0, ws - 120), ws)
        if nl_before >= 0:
            ws = nl_before + 1
        nl_after = text.find("\n", we, min(len(text), we + 120))
        if nl_after >= 0:
            we = nl_after
        if any(not (we <= es or ws >= ee) for es, ee, _ in selected):
            continue
        selected.append((ws, we, score))
        if len(selected) >= max_matches:
            break

    selected.sort(key=lambda item: item[0])
    matches: List[Dict[str, Any]] = []
    parts: List[str] = []
    used = 0
    for ws, we, score in selected:
        snippet = text[ws:we]
        remaining = max_chars - used
        if remaining <= 100:
            break
        if len(snippet) > remaining:
            snippet = snippet[:remaining]
            we = ws + len(snippet)
        matches.append({
            "offset": ws,
            "end_offset": we,
            "score": round(score, 2),
            "excerpt": snippet,
        })
        parts.append(f"[offset {ws}..{we}]\n{snippet}")
        used += len(snippet) + 24

    return matches, "\n\n...\n\n".join(parts)


def _format_success_payload(
    *,
    full_text: str,
    source_kind: str,
    source_url: str,
    transcription_quality: str,
    arxiv_id: Optional[str] = None,
    transcription_warning: Optional[str] = None,
    query: Optional[str] = None,
    offset: int = 0,
    max_chars: int = _DEFAULT_MAX_CHARS,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    cap = _clamp_max_chars(max_chars)
    total = len(full_text)
    out = _base_envelope(
        status="ok",
        source_kind=source_kind,
        source_url=source_url,
        arxiv_id=arxiv_id,
    )
    out["transcription_quality"] = transcription_quality
    if transcription_warning:
        out["transcription_warning"] = transcription_warning
    out["total_chars"] = total

    q = (query or "").strip()
    if q:
        matches, joined = _extract_query_excerpts(full_text, q, cap)
        out["query"] = q
        out["query_matched"] = bool(matches)
        out["matches"] = matches
        if matches:
            out["text"] = joined
            out["returned_chars"] = len(joined)
        else:
            start = max(0, min(int(offset or 0), total))
            excerpt = full_text[start : start + cap]
            out["offset"] = start
            out["returned_chars"] = len(excerpt)
            out["next_offset"] = start + len(excerpt) if start + len(excerpt) < total else None
            out["text"] = excerpt
            out["note"] = (
                "Query did not match directly in the extracted source; returning sequential excerpt "
                "from offset. Try shorter/alternative terms (e.g., theorem number or key symbols) or "
                "paginate with offset."
            )
    else:
        start = max(0, min(int(offset or 0), total))
        excerpt = full_text[start : start + cap]
        out["offset"] = start
        out["returned_chars"] = len(excerpt)
        out["next_offset"] = start + len(excerpt) if start + len(excerpt) < total else None
        out["text"] = excerpt

    if extra:
        out.update(extra)
    return out


# --------------------------------------------------------------------------- #
# Allowed local roots for workspace-scoped file reads                         #
# --------------------------------------------------------------------------- #

def _default_allowed_roots() -> List[Path]:
    roots: List[Path] = []
    repo_root = Path(__file__).resolve().parents[2]
    roots.append(repo_root)
    for env_name in ("DANUS_RUNTIME", "DANUS_PROJECT_DIR", "DANUS_AGENTS_ROOT"):
        val = os.environ.get(env_name, "").strip()
        if val:
            roots.append(Path(val))
    extra = os.environ.get("DANUS_PAPER_LOCAL_ROOTS", "").strip()
    if extra:
        for part in extra.split(os.pathsep):
            if part.strip():
                roots.append(Path(part.strip()))
    resolved: List[Path] = []
    for r in roots:
        try:
            rp = r.resolve()
        except OSError:
            continue
        if rp not in resolved:
            resolved.append(rp)
    return resolved


def _is_within_roots(target: Path, roots: Sequence[Path]) -> bool:
    for root in roots:
        try:
            target.relative_to(root)
            return True
        except ValueError:
            continue
    return False


# --------------------------------------------------------------------------- #
# Public entry point                                                          #
# --------------------------------------------------------------------------- #

def _read_arxiv(
    aid: str,
    *,
    query: Optional[str],
    offset: int,
    max_chars: int,
    timeout: int,
    resolver: Callable[..., Any],
    opener: Optional[Any],
) -> Dict[str, Any]:
    attempts: List[str] = []

    # 1. arXiv LaTeX source (highest fidelity for math notation & definitions).
    eprint_url = f"https://arxiv.org/e-print/{aid}"
    raw, meta = _http_fetch(eprint_url, timeout=timeout, resolver=resolver, opener=opener)
    if raw is not None:
        tex_text, pdf_bytes, note = _extract_arxiv_eprint_tex(raw)
        if tex_text:
            return _format_success_payload(
                full_text=tex_text,
                source_kind="arxiv_tex",
                source_url=meta.get("final_url", eprint_url),
                arxiv_id=aid,
                transcription_quality="verbatim_tex",
                query=query,
                offset=offset,
                max_chars=max_chars,
                extra={"note": note},
            )
        if pdf_bytes is not None:
            pdf_out = extract_pdf_text(pdf_bytes)
            if pdf_out["ok"]:
                return _format_success_payload(
                    full_text=pdf_out["text"],
                    source_kind="arxiv_pdf",
                    source_url=meta.get("final_url", eprint_url),
                    arxiv_id=aid,
                    transcription_quality=pdf_out["transcription_quality"],
                    transcription_warning=pdf_out.get("transcription_warning"),
                    query=query,
                    offset=offset,
                    max_chars=max_chars,
                    extra={"page_count": pdf_out.get("page_count"), "extractor": pdf_out.get("extractor")},
                )
            attempts.append(f"e-print pdf: {pdf_out.get('error')}")
        else:
            attempts.append(f"e-print: {note}")
    else:
        attempts.append(f"e-print: {meta.get('error')}")

    # 2. arXiv HTML (preserves MathML TeX annotations where available).
    html_url = f"https://arxiv.org/html/{aid}"
    raw_html, meta_html = _http_fetch(html_url, timeout=timeout, resolver=resolver, opener=opener)
    if raw_html is not None and (meta_html.get("content_type", "").startswith("text/html") or b"<html" in raw_html[:512].lower()):
        html_text = _extract_html_text(raw_html)
        if len(html_text) >= 200:
            return _format_success_payload(
                full_text=html_text,
                source_kind="arxiv_html",
                source_url=meta_html.get("final_url", html_url),
                arxiv_id=aid,
                transcription_quality="html_text",
                query=query,
                offset=offset,
                max_chars=max_chars,
            )
        attempts.append("arxiv html: empty or too short")
    else:
        attempts.append(f"arxiv html: {meta_html.get('error', 'non-html')}")

    # 3. arXiv PDF fallback.
    pdf_url = f"https://arxiv.org/pdf/{aid}.pdf"
    raw_pdf, meta_pdf = _http_fetch(pdf_url, timeout=timeout, resolver=resolver, opener=opener)
    if raw_pdf is not None:
        pdf_out = extract_pdf_text(raw_pdf)
        if pdf_out["ok"]:
            return _format_success_payload(
                full_text=pdf_out["text"],
                source_kind="arxiv_pdf",
                source_url=meta_pdf.get("final_url", pdf_url),
                arxiv_id=aid,
                transcription_quality=pdf_out["transcription_quality"],
                transcription_warning=pdf_out.get("transcription_warning"),
                query=query,
                offset=offset,
                max_chars=max_chars,
                extra={"page_count": pdf_out.get("page_count"), "extractor": pdf_out.get("extractor")},
            )
        return _base_envelope(
            status=pdf_out["status"],
            source_kind="arxiv_pdf",
            source_url=meta_pdf.get("final_url", pdf_url),
            arxiv_id=aid,
            error=f"{pdf_out.get('error')} (attempts: {'; '.join(attempts)})",
        )

    attempts.append(f"arxiv pdf: {meta_pdf.get('error')}")
    status = "not_found" if all("http_404" in a for a in attempts) else meta_pdf.get("status", "unavailable")
    return _base_envelope(
        status=status,
        source_kind="arxiv",
        source_url=f"https://arxiv.org/abs/{aid}",
        arxiv_id=aid,
        error="; ".join(attempts),
    )


def _read_local(
    local_path: str,
    *,
    query: Optional[str],
    offset: int,
    max_chars: int,
    allowed_roots: Optional[Sequence[Path]],
) -> Dict[str, Any]:
    raw_path = (local_path or "").strip()
    if not raw_path:
        return _base_envelope(status="error", source_kind="local", error="empty local_path")
    try:
        resolved = Path(raw_path).expanduser().resolve()
    except OSError as exc:
        return _base_envelope(status="error", source_kind="local", error=f"invalid local_path: {exc}")

    roots = [Path(r).resolve() for r in allowed_roots] if allowed_roots is not None else _default_allowed_roots()
    if not _is_within_roots(resolved, roots):
        return _base_envelope(
            status="error",
            source_kind="local",
            source_url=str(resolved),
            error="local_path is outside allowed workspace roots",
        )
    if not resolved.exists() or not resolved.is_file():
        return _base_envelope(
            status="not_found",
            source_kind="local",
            source_url=str(resolved),
            error="local file not found",
        )
    suffix = resolved.suffix.lower()
    if suffix not in _ALLOWED_LOCAL_SUFFIXES:
        return _base_envelope(
            status="unsupported_format",
            source_kind="local",
            source_url=str(resolved),
            error=f"unsupported local file extension {suffix!r}; allowed: {sorted(_ALLOWED_LOCAL_SUFFIXES)}",
        )
    try:
        size = resolved.stat().st_size
        if size > _MAX_LOCAL_BYTES:
            return _base_envelope(
                status="error",
                source_kind="local",
                source_url=str(resolved),
                error=f"local file too large ({size} bytes > {_MAX_LOCAL_BYTES})",
            )
        raw = resolved.read_bytes()
    except OSError as exc:
        return _base_envelope(status="error", source_kind="local", source_url=str(resolved), error=f"read_error: {exc}")

    if suffix == ".pdf" or raw.startswith(b"%PDF-"):
        pdf_out = extract_pdf_text(raw)
        if not pdf_out["ok"]:
            out = _base_envelope(
                status=pdf_out["status"],
                source_kind="local_pdf",
                source_url=str(resolved),
                error=pdf_out.get("error"),
            )
            out["transcription_quality"] = pdf_out.get("transcription_quality")
            return out
        return _format_success_payload(
            full_text=pdf_out["text"],
            source_kind="local_pdf",
            source_url=str(resolved),
            transcription_quality=pdf_out["transcription_quality"],
            transcription_warning=pdf_out.get("transcription_warning"),
            query=query,
            offset=offset,
            max_chars=max_chars,
            extra={"page_count": pdf_out.get("page_count"), "extractor": pdf_out.get("extractor")},
        )

    if suffix in (".html", ".htm"):
        return _format_success_payload(
            full_text=_extract_html_text(raw),
            source_kind="local_html",
            source_url=str(resolved),
            transcription_quality="html_text",
            query=query,
            offset=offset,
            max_chars=max_chars,
        )

    quality = "verbatim_tex" if suffix == ".tex" else "plain_text"
    return _format_success_payload(
        full_text=_decode_text(raw),
        source_kind="local_text",
        source_url=str(resolved),
        transcription_quality=quality,
        query=query,
        offset=offset,
        max_chars=max_chars,
    )


def read_paper(
    *,
    arxiv_id: Optional[str] = None,
    url: Optional[str] = None,
    local_path: Optional[str] = None,
    query: Optional[str] = None,
    offset: int = 0,
    max_chars: int = _DEFAULT_MAX_CHARS,
    timeout: int = _DEFAULT_TIMEOUT,
    allowed_roots: Optional[Sequence[Path]] = None,
    resolver: Callable[..., Any] = socket.getaddrinfo,
    opener: Optional[Any] = None,
) -> Dict[str, Any]:
    """Read and extract bounded primary-source text from an arXiv paper, URL, or local file.

    Supply exactly one primary locator: ``arxiv_id``, ``url``, or ``local_path``.
    For arXiv papers, automatically prefers LaTeX source over HTML over PDF.
    """
    locators = [bool(arxiv_id and arxiv_id.strip()), bool(url and url.strip()), bool(local_path and local_path.strip())]
    if sum(locators) == 0:
        return _base_envelope(
            status="error",
            error="provide one of arxiv_id, url, or local_path",
        )
    if sum(locators) > 1:
        return _base_envelope(
            status="error",
            error="provide only one of arxiv_id, url, or local_path per call",
        )

    if local_path and local_path.strip():
        return _read_local(
            local_path,
            query=query,
            offset=offset,
            max_chars=max_chars,
            allowed_roots=allowed_roots,
        )

    if arxiv_id and arxiv_id.strip():
        aid = normalize_arxiv_id(arxiv_id)
        if not aid:
            return _base_envelope(status="error", source_kind="arxiv", error=f"invalid arxiv_id: {arxiv_id!r}")
        return _read_arxiv(
            aid,
            query=query,
            offset=offset,
            max_chars=max_chars,
            timeout=timeout,
            resolver=resolver,
            opener=opener,
        )

    clean_url = (url or "").strip()
    url_arxiv = extract_arxiv_id_from_url(clean_url)
    if url_arxiv:
        return _read_arxiv(
            url_arxiv,
            query=query,
            offset=offset,
            max_chars=max_chars,
            timeout=timeout,
            resolver=resolver,
            opener=opener,
        )

    raw, meta = _http_fetch(clean_url, timeout=timeout, resolver=resolver, opener=opener)
    if raw is None:
        return _base_envelope(
            status=meta.get("status", "unavailable"),
            source_kind="url",
            source_url=meta.get("final_url", clean_url),
            error=meta.get("error", "fetch_failed"),
        )

    final_url = meta.get("final_url", clean_url)
    ctype = meta.get("content_type", "")
    if raw.startswith(b"%PDF-") or ctype == "application/pdf":
        pdf_out = extract_pdf_text(raw)
        if not pdf_out["ok"]:
            out = _base_envelope(
                status=pdf_out["status"],
                source_kind="url_pdf",
                source_url=final_url,
                error=pdf_out.get("error"),
            )
            out["transcription_quality"] = pdf_out.get("transcription_quality")
            return out
        return _format_success_payload(
            full_text=pdf_out["text"],
            source_kind="url_pdf",
            source_url=final_url,
            transcription_quality=pdf_out["transcription_quality"],
            transcription_warning=pdf_out.get("transcription_warning"),
            query=query,
            offset=offset,
            max_chars=max_chars,
            extra={"page_count": pdf_out.get("page_count"), "extractor": pdf_out.get("extractor")},
        )

    if ctype in ("text/html", "application/xhtml+xml") or b"<html" in raw[:512].lower() or b"<!doctype html" in raw[:512].lower():
        return _format_success_payload(
            full_text=_extract_html_text(raw),
            source_kind="url_html",
            source_url=final_url,
            transcription_quality="html_text",
            query=query,
            offset=offset,
            max_chars=max_chars,
        )

    if ctype.startswith("text/") or ctype in ("application/x-tex", "application/json", ""):
        if b"\x00" in raw[:4096]:
            return _base_envelope(
                status="unsupported_format",
                source_kind="url",
                source_url=final_url,
                error=f"binary content ({ctype or 'unknown'}) is not a supported text, HTML, or PDF paper source",
            )
        return _format_success_payload(
            full_text=_decode_text(raw[:_MAX_EXTRACTED_TEX_BYTES]),
            source_kind="url_text",
            source_url=final_url,
            transcription_quality="plain_text",
            query=query,
            offset=offset,
            max_chars=max_chars,
        )

    return _base_envelope(
        status="unsupported_format",
        source_kind="url",
        source_url=final_url,
        error=f"unsupported content-type: {ctype}",
    )
