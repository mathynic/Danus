"""Offline tests for the human-summary HTML/PDF render pipeline (md2html.js & render_pdf.sh)."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SKILL_DIR = _REPO_ROOT / ".agents" / "skills" / "human-summary"
_MD2HTML = _SKILL_DIR / "md2html.js"
_RENDER_PDF = _SKILL_DIR / "render_pdf.sh"


def _node_bin() -> str | None:
    bundled = _REPO_ROOT / "runtime" / "node22" / "bin" / "node"
    if bundled.is_file() and os.access(bundled, os.X_OK):
        return str(bundled)
    return shutil.which("node")


def test_md2html_preserves_code_escaped_dollar_escapes_title_and_warns_on_katex_error():
    node = _node_bin()
    if not node or not (_SKILL_DIR / "node_modules" / "katex").is_dir():
        pytest.skip("node or katex node_modules not provisioned")

    md_input = (
        "# Sample Report\n\n"
        "Cost is \\$50 and \\$100 (not math), while $x^2 + 1 = 0$ is math.\n\n"
        "Inline code `$not_math$` and fenced code:\n\n"
        "```bash\n"
        "echo $HOME && echo $$PID\n"
        "```\n\n"
        "Broken formula: $\\invalidkatexmacro{x}$.\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        in_md = Path(tmp) / "in.md"
        out_html = Path(tmp) / "out.html"
        in_md.write_text(md_input, encoding="utf-8")
        cp = subprocess.run(
            [node, str(_MD2HTML), str(in_md), str(out_html), "Title <script>alert(1)</script>"],
            capture_output=True, text=True, check=False,
        )
        assert cp.returncode == 0, cp.stderr
        html = out_html.read_text(encoding="utf-8")
        # Escaped title
        assert "<title>Title &lt;script&gt;alert(1)&lt;/script&gt;</title>" in html
        # Escaped \$ became literal $, not KaTeX
        assert "Cost is $50 and $100 (not math)" in html
        # Code spans and fences were not touched by math stashing
        assert "<code>$not_math$</code>" in html
        assert "echo $HOME &amp;&amp; echo $$PID" in html
        # Print CSS hygiene present
        assert "@media print" in html and "break-after:avoid" in html
        # KaTeX error warning surfaced on stderr
        assert "WARNING: 1 KaTeX formula error(s)" in cp.stderr


def test_render_pdf_fails_honestly_on_chrome_failure_and_succeeds_on_valid_pdf():
    if not shutil.which("bash") or not (_SKILL_DIR / "node_modules" / "katex").is_dir():
        pytest.skip("bash or katex node_modules not available")

    with tempfile.TemporaryDirectory() as tmp:
        tmpd = Path(tmp)
        in_md = tmpd / "report.md"
        in_md.write_text("# Test\n\nFor $n \\ge 1$, $n+0=n$.\n", encoding="utf-8")

        # 1) Failing Chrome stub (writes nothing, exits 1) -> render_pdf.sh MUST fail nonzero!
        bad_chrome = tmpd / "bad-chrome"
        bad_chrome.write_text("#!/usr/bin/env bash\necho 'chrome crashed' >&2\nexit 1\n", encoding="utf-8")
        bad_chrome.chmod(bad_chrome.stat().st_mode | stat.S_IXUSR)
        out_bad = tmpd / "nested" / "bad.pdf"
        env_bad = os.environ.copy()
        env_bad["DANUS_CHROME_BIN"] = str(bad_chrome)
        cp_bad = subprocess.run(
            ["bash", str(_RENDER_PDF), str(in_md), str(out_bad), "Test"],
            env=env_bad, capture_output=True, text=True, check=False,
        )
        assert cp_bad.returncode != 0
        assert "FAIL" in cp_bad.stderr and "chrome crashed" in cp_bad.stderr

        # 2) Good Chrome stub (writes valid %PDF- header) -> succeeds and creates parent dir!
        good_chrome = tmpd / "good-chrome"
        good_chrome.write_text(
            "#!/usr/bin/env bash\n"
            "for a in \"$@\"; do\n"
            "  case \"$a\" in --print-to-pdf=*) printf '%%PDF-1.4\\n%%%%EOF\\n' > \"${a#--print-to-pdf=}\" ;; esac\n"
            "done\n",
            encoding="utf-8",
        )
        good_chrome.chmod(good_chrome.stat().st_mode | stat.S_IXUSR)
        out_good = tmpd / "deep" / "dir" / "good.pdf"
        env_good = os.environ.copy()
        env_good["DANUS_CHROME_BIN"] = str(good_chrome)
        cp_good = subprocess.run(
            ["bash", str(_RENDER_PDF), str(in_md), str(out_good), "Test"],
            env=env_good, capture_output=True, text=True, check=False,
        )
        assert cp_good.returncode == 0, cp_good.stderr
        assert out_good.is_file() and out_good.read_bytes().startswith(b"%PDF-")
