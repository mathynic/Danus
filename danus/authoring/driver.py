"""One-shot isolated Pi driver for the main-only artifact renderers.

Both ``danus.write_paper`` and ``danus.human_summary`` delegate the heavy
generation (the full ``.tex`` / report / auditor report) to a local Pi model. The
prompt is large (it embeds the style guide / writer prompt plus
the fact-graph content), so it goes on **stdin**, not argv — argv can't reliably
hold it. Pi's **stdout is the artifact**: the model emits the document, the
driver captures it.

Isolation by construction: Pi runs with ``cwd`` = a fresh empty
``tempfile.TemporaryDirectory()`` so it has nothing local to read. The prompt
(assembled by each renderer's ``assemble.py``) already embeds everything the role
needs — including ``AGENTS.md`` — so Pi relies only on the embedded prompt, not
on files it might discover on disk. NB: the ``--sandbox read-only`` flag bounds
*writes*, not necessarily *reads*; the empty cwd + fully-embedded prompt are what
actually give the isolation.

Two profiles share this one driver (see ``run_agent``):

- the **offline default** (writer / auditor / reviser) disables every tool and
  every ambient resource type; the empty cwd + embedded prompt are the whole world;
- the **networked variant** (reference verifier) explicitly loads only the Danus
  verifier extension and an optional configured web-search extension. Its tool
  allow-list contains ``search_arxiv_theorems`` and, only when configured,
  ``web_search``. Built-in shell/read/write/edit tools remain unavailable.


Config (env, read at call time):
  DANUS_PI_BIN                    Pi binary
  DANUS_PI_WEB_SEARCH_EXTENSION   optional explicit web-search extension path
  model/thinking                  supplied explicitly by each renderer service
  timeout             default 7200s (0 = no timeout)
"""

from __future__ import annotations

import os
import subprocess
import tempfile

from danus import harness

DEFAULT_MODEL = harness.DEFAULT_MODEL
DEFAULT_EFFORT = harness.DEFAULT_EFFORT
DEFAULT_TIMEOUT = 7200


def default_model() -> str:
    """Legacy neutral default retained for downstream compatibility tests."""
    return harness.resolve_model()


def default_effort() -> str:
    """Legacy neutral thinking default retained for downstream compatibility."""
    return harness.resolve_thinking()


def run_agent(
    prompt: str,
    *,
    model: str = DEFAULT_MODEL,
    thinking: str = DEFAULT_EFFORT,
    timeout: int = DEFAULT_TIMEOUT,
    networked: bool = False,
    gateway_role: str = "verifier",
    json_mode: bool = False,
) -> subprocess.CompletedProcess:
    """Drive Pi once: prompt on stdin and artifact-only text on stdout.

    Runs with ``cwd`` = a fresh empty temp dir (isolation). Returns the
    ``CompletedProcess`` verbatim (stdout/stderr/returncode); the caller decides
    honesty (a nonzero returncode / empty stdout / timeout is NOT success). Raises
    ``subprocess.TimeoutExpired`` on timeout and ``FileNotFoundError`` if the Pi
    binary is absent — the server translates both into an honest non-``ok`` status.

    The offline profile has zero tools/context resources. The networked profile
    loads the Danus bridge in verifier role and may add one explicitly configured
    web-search extension; both profiles retain the fresh empty cwd.
    """
    pi_bin = harness.resolve_binary(harness.PI)
    if networked:
        cmd = harness.build_command(
            harness.AUTHOR_NETWORKED_TEXT,
            backend=harness.PI,
            binary=pi_bin,
            model=model,
            thinking=thinking,
            extension=harness.pi_extension_path(),
            web_extension=harness.pi_web_extension_path(),
            json_mode=json_mode,
        )
    else:
        cmd = harness.build_command(
            harness.AUTHOR_OFFLINE_TEXT,
            backend=harness.PI,
            binary=pi_bin,
            model=model,
            thinking=thinking,
            json_mode=json_mode,
        )
    env = harness.subprocess_environment(pi_bin)
    env["DANUS_EXECUTION_PROFILE"] = (
        harness.AUTHOR_NETWORKED_TEXT if networked else harness.AUTHOR_OFFLINE_TEXT
    )
    if networked:
        env["DANUS_ROLE"] = gateway_role
    with tempfile.TemporaryDirectory(prefix="danus-authoring-pi-") as empty_cwd:
        return subprocess.run(
            cmd,
            input=prompt,
            cwd=empty_cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout if timeout and timeout > 0 else None,
        )


# Compatibility alias for integrations that still call ``run_codex``.
run_codex = run_agent
