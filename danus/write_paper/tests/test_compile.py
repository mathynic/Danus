"""Offline tests for .agents/skills/write-paper/driver/compile_verify.sh."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_COMPILE_VERIFY = _REPO_ROOT / ".agents" / "skills" / "write-paper" / "driver" / "compile_verify.sh"


def _make_fake_pdflatex(path: Path, *, log_text: str, rc: int = 0, write_pdf: bool = True) -> None:
    script = (
        "#!/usr/bin/env bash\n"
        "stem='main'\n"
        "for a in \"$@\"; do\n"
        "  case \"$a\" in *.tex) stem=\"${a%.tex}\" ;; esac\n"
        "done\n"
        f"cat <<'EOF' > \"${{stem}}.log\"\n{log_text}\nEOF\n"
        + ("printf '%%PDF-1.4\\n%%%%EOF\\n' > \"${stem}.pdf\"\n" if write_pdf else "")
        + f"exit {rc}\n"
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def test_compile_verify_autodetects_runtime_pdflatex_and_rejects_multiply_defined_labels():
    if not shutil.which("bash"):
        pytest.skip("bash not available")

    with tempfile.TemporaryDirectory() as tmp:
        tmpd = Path(tmp)
        tex = tmpd / "main.tex"
        tex.write_text("\\documentclass{amsart}\\begin{document}Hi\\end{document}\n", encoding="utf-8")

        # 1) Clean fake pdflatex supplied via DANUS_PDFLATEX_BIN (simulating runtime/bin/pdflatex)
        #    with a restricted PATH that has NO system pdflatex/tectonic.
        good_bin = tmpd / "fake-pdflatex"
        _make_fake_pdflatex(good_bin, log_text="Output written on main.pdf (1 page).")
        env_good = {
            "PATH": "/usr/bin:/bin",
            "DANUS_PDFLATEX_BIN": str(good_bin),
        }
        cp_ok = subprocess.run(
            ["bash", str(_COMPILE_VERIFY), str(tex)],
            env=env_good, capture_output=True, text=True, check=False,
        )
        assert cp_ok.returncode == 0, cp_ok.stderr
        assert "COMPILE OK" in cp_ok.stdout
        assert (tmpd / "main.pdf").read_bytes().startswith(b"%PDF-")

        # 2) Multiply-defined labels MUST fail the compile gate.
        dup_bin = tmpd / "dup-pdflatex"
        _make_fake_pdflatex(
            dup_bin,
            log_text=(
                "LaTeX Warning: Label `thm:main' multiply defined.\n"
                "LaTeX Warning: There were multiply-defined labels.\n"
            ),
        )
        env_dup = {
            "PATH": "/usr/bin:/bin",
            "DANUS_PDFLATEX_BIN": str(dup_bin),
        }
        cp_dup = subprocess.run(
            ["bash", str(_COMPILE_VERIFY), str(tex)],
            env=env_dup, capture_output=True, text=True, check=False,
        )
        assert cp_dup.returncode == 1
        assert "multiply-defined labels" in cp_dup.stderr

        # 3) No engine anywhere (empty PATH + missing DANUS_PDFLATEX_BIN) exits 3 cleanly.
        env_none = {
            "PATH": "/usr/bin:/bin",
            "DANUS_PDFLATEX_BIN": str(tmpd / "does-not-exist"),
        }
        if not shutil.which("pdflatex", path="/usr/bin:/bin") and not shutil.which("tectonic", path="/usr/bin:/bin"):
            cp_none = subprocess.run(
                ["bash", str(_COMPILE_VERIFY), str(tex)],
                env=env_none, capture_output=True, text=True, check=False,
            )
            assert cp_none.returncode == 3
