"""Shared pure primitives for the artifact renderers.

The machinery ``danus.write_paper`` and ``danus.human_summary`` share:

- ``resolve_project`` — the ``DANUS_AGENTS_ROOT`` / ``DANUS_PROJECT_DIR``
  resolution with path-escape validation;
- ``section`` — the BEGIN/END prompt-section wrapper;
- ``read_fixed`` / ``read_project`` — verbatim, fail-loud file reads;
- ``body_sections`` — the frontmatter-stripping fact-body scrub;
- ``classify_outcome`` — the honesty classifier over a ``CompletedProcess`` or a
  raised exception, with the "no artifact"/"no report" noun parameterized;
- ``leak_findings`` — a generic leak scanner; the caller supplies its own patterns.

No network or model call occurs here; every function is pure/testable.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

_STDERR_TAIL_CHARS = 2000


# --------------------------------------------------------------------------- #
# project resolution (env read at CALL time — testable / reconfigurable)      #
# --------------------------------------------------------------------------- #

def resolve_project(project: Optional[str] = None) -> Path:
    """Resolve the project dir to operate on.

    ``project`` (the main agent's per-call selector) names a project under
    ``DANUS_AGENTS_ROOT`` (``<root>/<project>``); the name is validated to a
    single path segment so it can never escape the agents root. With no
    ``project`` we fall back to ``DANUS_PROJECT_DIR``."""
    agents_root = os.environ.get("DANUS_AGENTS_ROOT", "")
    project_dir = os.environ.get("DANUS_PROJECT_DIR", "")
    if project:
        if not agents_root:
            raise RuntimeError("DANUS_AGENTS_ROOT is not set; cannot resolve a project by name")
        if not PROJECT_NAME_RE.match(project):
            raise RuntimeError(f"invalid project name: {project!r}")
        pdir = Path(agents_root) / project
        if not pdir.is_dir():
            raise RuntimeError(f"no such project: {project!r} (under {agents_root})")
        return pdir
    if not project_dir:
        raise RuntimeError("DANUS_PROJECT_DIR is not set and no project was given")
    return Path(project_dir)


# --------------------------------------------------------------------------- #
# prompt section helpers                                                      #
# --------------------------------------------------------------------------- #

def section(name: str, body: str) -> str:
    """Wrap ``body`` in explicit BEGIN/END delimiters so tests can assert a
    section's presence/absence and codex can navigate the prompt."""
    return f"\n\n===== BEGIN {name} =====\n{body}\n===== END {name} =====\n"


def read_fixed(skill_dir: Path, rel: str) -> str:
    """Read a fixed skill file **verbatim, in full**. Fail loudly if missing —
    never emit a partial prompt with a silently-dropped required file."""
    path = Path(skill_dir) / rel
    if not path.is_file():
        raise FileNotFoundError(
            f"required fixed file is missing: {path} (skill_dir={skill_dir})"
        )
    return path.read_text(encoding="utf-8")


def read_project(project_dir: Path, rel: str) -> str:
    """Read a required per-project file verbatim; fail loudly if missing."""
    path = Path(project_dir) / rel
    if not path.is_file():
        raise FileNotFoundError(f"required project file is missing: {path}")
    return path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# fact-body scrub                                                             #
# --------------------------------------------------------------------------- #

def body_sections(raw: str) -> str:
    """The fact's body — everything from the first ``## `` heading on (i.e. the
    ``## statement`` / ``## proof`` / ``## intuition`` sections), with the YAML
    frontmatter STRIPPED. This is the scrub: no ``fact_id`` / ``author`` /
    ``problem_id`` / ``predecessors`` / ``glossary_introduces`` / ``external_refs``
    reaches the codex — the renderer works from mathematics, not pipeline ids. The
    body math is preserved verbatim; never summarize a proof."""
    lines = raw.splitlines()
    for i, line in enumerate(lines):
        if line.lstrip().startswith("## "):
            return "\n".join(lines[i:]).rstrip() + "\n"
    # No body headings (malformed fact) — return the content after the closing
    # frontmatter fence rather than leaking the frontmatter.
    if lines and lines[0].strip() == "---":
        close = next((j for j in range(1, len(lines)) if lines[j].strip() == "---"), None)
        if close is not None:
            return "\n".join(lines[close + 1:]).strip() + "\n"
    return raw.strip() + "\n"


# --------------------------------------------------------------------------- #
# harness-outcome honesty classifier                                          #
# --------------------------------------------------------------------------- #

def classify_outcome(cp_or_exc: Any, *, artifact_noun: str = "artifact") -> Dict[str, Any]:
    """Classify an isolated model run honestly into a small dict.

    ``cp_or_exc`` is either a ``subprocess.CompletedProcess`` (the driver
    returned) or the exception the driver raised (``TimeoutExpired`` /
    ``FileNotFoundError``). Returns ``{status, returncode, stdout, stderr_tail}``
    plus an ``error`` message when not ``ok``. ``status="ok"`` requires a zero exit
    code AND non-empty stdout — a nonzero exit, a timeout, a missing binary, or
    empty stdout is never reported as success. ``artifact_noun`` names the thing
    that was expected ("artifact" / "report") for the empty-stdout message."""
    if isinstance(cp_or_exc, subprocess.TimeoutExpired):
        return {"status": "timeout", "returncode": None, "stdout": "",
                "stderr_tail": "", "error": f"Pi timed out after {cp_or_exc.timeout}s"}
    if isinstance(cp_or_exc, FileNotFoundError):
        return {"status": "error", "returncode": None, "stdout": "",
                "stderr_tail": "", "error": f"Pi binary not found: {cp_or_exc}"}

    cp = cp_or_exc
    stdout = cp.stdout or ""
    stderr_tail = (cp.stderr or "")[-_STDERR_TAIL_CHARS:]
    if cp.returncode != 0:
        return {"status": "error", "returncode": cp.returncode, "stdout": stdout,
                "stderr_tail": stderr_tail,
                "error": f"Pi exited with nonzero code {cp.returncode}"}
    if not stdout.strip():
        return {"status": "error", "returncode": cp.returncode, "stdout": "",
                "stderr_tail": stderr_tail,
                "error": f"Pi produced empty stdout (no {artifact_noun})"}
    return {"status": "ok", "returncode": cp.returncode, "stdout": stdout,
            "stderr_tail": stderr_tail}


# --------------------------------------------------------------------------- #
# generic leak scanner                                                        #
# --------------------------------------------------------------------------- #

def leak_findings(text: str, patterns: Sequence[Tuple[str, str]], max_per_pattern: int = 5) -> List[str]:
    """Every leak-pattern hit in ``text`` (human-readable, deduplicated). Each
    ``patterns`` entry is ``(regex, label)``; the caller supplies the pattern
    set appropriate to its artifact. Reports up to ``max_per_pattern`` distinct
    matched tokens per pattern so multiple leaks in one category are not hidden.
    Empty list ⇒ the text is clean of every supplied pattern."""
    hits: List[str] = []
    for pattern, label in patterns:
        seen: List[str] = []
        for m in re.finditer(pattern, text):
            tok = m.group(0)
            if tok not in seen:
                seen.append(tok)
                hits.append(f"{label}: matched {tok!r}")
                if len(seen) >= max_per_pattern:
                    break
    return hits


# --------------------------------------------------------------------------- #
# Pi JSONL output decoder + lossless JSON repair (shared by authoring tools)  #
# --------------------------------------------------------------------------- #

def extract_pi_output(
    stdout: str,
    *,
    artifact_noun: str = "artifact",
) -> Tuple[Optional[str], Optional[str]]:
    """Decode Pi JSONL stdout when present, validating ``stopReason == 'stop'``.

    If ``stdout`` is plain text (non-JSONL, e.g. from test stubs or legacy
    non-JSON callers), returns ``(stdout, None)`` unchanged so mocks remain
    backward-compatible while real ``--mode json`` Pi runs catch truncated
    ``maxTokens`` / ``length`` / ``aborted`` / ``error`` completions honestly.
    """
    lines = [ln for ln in (stdout or "").splitlines() if ln.strip()]
    if not lines:
        return None, f"Pi produced empty stdout (no {artifact_noun})"
    try:
        first = json.loads(lines[0])
    except json.JSONDecodeError:
        return stdout, None
    if not isinstance(first, dict) or not isinstance(first.get("type"), str):
        return stdout, None

    final_texts: List[str] = []
    last_stop_error: Optional[str] = None
    last_provider_error: Optional[str] = None
    for number, line in enumerate(lines, start=1):
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return None, f"Pi JSONL stdout line {number} is not valid JSON"
        if not isinstance(event, dict):
            continue
        etype = event.get("type")
        if etype in ("error", "provider_error"):
            msg = next(
                (event.get(k) for k in ("message", "error", "errorMessage", "detail")
                 if isinstance(event.get(k), str) and event.get(k)),
                "provider error",
            )
            last_provider_error = f"Pi emitted error event: {msg}"
            continue
        if etype != "message_end":
            continue
        message = event.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        stop_reason = message.get("stopReason")
        if stop_reason == "toolUse":
            continue
        if stop_reason != "stop":
            err_detail = next(
                (message.get(k) for k in ("errorMessage", "error", "message")
                 if isinstance(message.get(k), str) and message.get(k)),
                "",
            )
            suffix = f": {err_detail}" if err_detail else ""
            last_stop_error = f"Pi stopped early with stopReason={stop_reason!r}{suffix}"
            continue
        content = message.get("content")
        if not isinstance(content, list):
            return None, "Pi final assistant message has invalid content"
        blocks = [b.get("text") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        if not blocks or any(not isinstance(b, str) for b in blocks):
            return None, "Pi final assistant message has no usable text blocks"
        # A completed assistant message with stopReason=="stop" supersedes any
        # earlier transient error that Pi's built-in auto-retry recovered from.
        last_stop_error = None
        last_provider_error = None
        final_texts.append("\n".join(blocks))

    if last_stop_error is not None:
        return None, last_stop_error
    if last_provider_error is not None:
        return None, last_provider_error
    if not final_texts:
        return None, "Pi JSONL stream contained no completed assistant message"
    return "\n".join(final_texts), None


def sanitize_json_escapes_and_commas(text: str) -> str:
    """Lossless fallback fixer for unescaped LaTeX backslashes and trailing commas
    in JSON strings. Only invoked when strict ``json.JSONDecoder`` fails."""
    out: List[str] = []
    n = len(text)
    i = 0
    in_string = False
    valid_escapes = frozenset(('"', "\\", "/", "b", "f", "n", "r", "t"))
    hex_chars = frozenset("0123456789abcdefABCDEF")

    while i < n:
        ch = text[i]
        if in_string:
            if ch == '"':
                in_string = False
                out.append(ch)
                i += 1
            elif ch == "\\":
                if i + 1 >= n:
                    out.append("\\\\")
                    i += 1
                else:
                    nxt = text[i + 1]
                    if nxt in ("b", "f", "r") and i + 2 < n and text[i + 2].isalpha():
                        # In LaTeX-bearing JSON strings, \frac, \ref, \beta, \begin, \forall,
                        # \rho are LaTeX control sequences, not JSON control chars (\b/\f/\r).
                        out.append("\\\\")
                        out.append(nxt)
                        i += 2
                    elif nxt in valid_escapes:
                        out.append("\\")
                        out.append(nxt)
                        i += 2
                    elif nxt == "u" and i + 5 < n and all(c in hex_chars for c in text[i + 2 : i + 6]):
                        out.append(text[i : i + 6])
                        i += 6
                    else:
                        out.append("\\\\")
                        out.append(nxt)
                        i += 2
            elif ch == "\n":
                out.append("\\n")
                i += 1
            elif ch == "\r":
                out.append("\\r")
                i += 1
            elif ch == "\t":
                out.append("\\t")
                i += 1
            else:
                out.append(ch)
                i += 1
        else:
            if ch == '"':
                in_string = True
                out.append(ch)
                i += 1
            elif ch == ",":
                j = i + 1
                while j < n and text[j] in " \t\r\n":
                    j += 1
                if j < n and text[j] in "}]":
                    i += 1
                    continue
                out.append(ch)
                i += 1
            else:
                out.append(ch)
                i += 1
    return "".join(out)
