"""Harness-neutral process launcher used by every Danus agent execution site.

Worker rounds, verification, and isolated authoring use Pi. The Codex builders
remain as compatibility paths.

All configuration is resolved at call time so long-running services remain
testable and can be reconfigured without being re-imported.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Dict, List, Literal, Optional, Tuple

_REPO_ROOT = Path(__file__).resolve().parents[1]

DEFAULT_MODEL = "gpt-5.5"
DEFAULT_THINKING = "xhigh"
# Compatibility name retained while callers/tests still speak in Codex terms.
DEFAULT_EFFORT = DEFAULT_THINKING

CODEX = "codex"
PI = "pi"

WORKER_JSON = "worker_json"
VERIFIER_TEXT = "verifier_text"
AUTHOR_OFFLINE_TEXT = "author_offline_text"
AUTHOR_NETWORKED_TEXT = "author_networked_text"

ExecutionProfile = Literal[
    "worker_json",
    "verifier_text",
    "author_offline_text",
    "author_networked_text",
]

EXECUTION_PROFILES: Tuple[ExecutionProfile, ...] = (
    WORKER_JSON,
    VERIFIER_TEXT,
    AUTHOR_OFFLINE_TEXT,
    AUTHOR_NETWORKED_TEXT,
)


def resolve_binary(backend: str = CODEX) -> str:
    """Resolve the active harness binary at call time.

    Precedence follows the existing Codex contract: ``DANUS_CODEX_BIN``, legacy
    ``CODEX_BIN``, the deployment wrapper, PATH, then a bare ``codex`` fallback.
    """

    if backend not in (CODEX, PI):
        raise ValueError(f"unknown harness backend: {backend}")
    if backend == PI:
        override = os.environ.get("DANUS_PI_BIN")
        name = "pi"
    else:
        override = os.environ.get("DANUS_CODEX_BIN") or os.environ.get("CODEX_BIN")
        name = "codex"
    if override:
        if os.path.isabs(override):
            return override
        return shutil.which(override) or override
    wrapper = _REPO_ROOT / "bin" / name
    if wrapper.exists():
        return str(wrapper)
    return shutil.which(name) or name


def pi_extension_path() -> str:
    """Return the absolute, explicit Danus tool extension entry point."""

    return str((_REPO_ROOT / ".pi" / "extensions" / "danus-tools" / "index.ts").resolve())


_WEB_SEARCH_BACKENDS = frozenset({"codex_cli", "mwmbl", "searxng", "brave"})


def _require_web_search_backend() -> str:
    backend = os.environ.get("DANUS_WEB_SEARCH_BACKEND", "codex_cli").strip().lower()
    backend = backend or "codex_cli"
    if backend not in _WEB_SEARCH_BACKENDS:
        raise RuntimeError(
            f"DANUS_WEB_SEARCH_BACKEND={backend or '<empty>'} is not allowed for "
            "research profiles; configure codex_cli or another supported "
            "web-search backend"
        )
    return backend


def pi_web_extension_path() -> str:
    """Return the required web-search extension for every networked Pi profile.

    Research must not silently start without web search. ``codex_cli`` is the
    default backend; an explicit ``off`` is therefore a configuration error
    rather than a request to remove the tool surface.
    """

    _require_web_search_backend()
    override = os.environ.get("DANUS_PI_WEB_SEARCH_EXTENSION")
    if override:
        return str(Path(override).expanduser().resolve())
    return str((_REPO_ROOT / ".pi/extensions/web-search/index.ts").resolve())


def resolve_model(*override_env_names: str, default: str = DEFAULT_MODEL) -> str:
    """Return the first service override, neutral model, or default."""

    for name in override_env_names:
        value = os.environ.get(name)
        if value:
            return value
    return os.environ.get("DANUS_CODEX_MODEL") or default


def resolve_thinking(
    *override_env_names: str,
    default: str = DEFAULT_THINKING,
) -> str:
    """Return the first service override, neutral thinking value, or default."""

    for name in override_env_names:
        value = os.environ.get(name)
        if value:
            return value
    return os.environ.get("DANUS_CODEX_EFFORT") or default


def subprocess_environment(binary: str) -> Dict[str, str]:
    """Return an environment copy that can execute a concrete harness path."""

    env = os.environ.copy()
    if os.path.dirname(binary):
        binary_dir = os.path.dirname(os.path.abspath(binary))
        if binary_dir and binary_dir != ".":
            existing = env.get("PATH", "")
            parts = existing.split(os.pathsep) if existing else []
            if binary_dir not in parts:
                env["PATH"] = binary_dir + (
                    os.pathsep + existing if existing else ""
                )
    return env


def codex_exec_command(
    binary: str,
    model: str,
    thinking: str,
    *tail: str,
) -> List[str]:
    """Build the historical Codex prefix and append ``tail`` verbatim."""

    return [
        binary,
        "exec",
        "--model",
        model,
        "--config",
        f'model_reasoning_effort="{thinking}"',
        *tail,
    ]


def pi_worker_command(
    binary: str,
    model: str,
    thinking: str,
    prompt: str,
    *,
    extension: Optional[str] = None,
    web_extension: Optional[str] = None,
    contract_file: Optional[str] = None,
    skills_dir: Optional[str] = None,
) -> List[str]:
    """Build one fresh, non-interactive Pi worker round.

    Context-file, skill, prompt-template, and theme auto-discovery are disabled
    so Pi never walks upward to inherit the repo-root main-agent ``AGENTS.md``
    or main-agent ``.agents/skills/``. When ``contract_file`` / ``skills_dir``
    are provided they are loaded explicitly.
    """

    default_web = pi_web_extension_path()
    web = web_extension or default_web
    command = [
        binary,
        "--mode", "json",
        "--print",
        "--no-session",
        "--approve",
        "--no-context-files",
        "--no-skills",
        "--no-prompt-templates",
        "--no-themes",
        "--no-extensions",
        "--extension", extension or pi_extension_path(),
        *(["--extension", web] if web else []),
    ]
    if contract_file:
        command.extend(["--append-system-prompt", contract_file])
    if skills_dir:
        command.extend(["--skill", skills_dir])
    command.extend([
        "--model", model,
        "--thinking", thinking,
        prompt,
    ])
    return command


def pi_verifier_command(
    binary: str,
    model: str,
    thinking: str,
    prompt: str,
    *,
    extension: Optional[str] = None,
    web_extension: Optional[str] = None,
    contract_file: Optional[str] = None,
    skills_dir: Optional[str] = None,
) -> List[str]:
    """Build one cold, least-privilege Pi proof-verification call.

    Auto-discovery of ancestor ``AGENTS.md`` and ``.agents/skills/`` is
    disabled so verifiers never inherit the repo-root main-agent contract or
    main-agent skills.
    """

    default_web = pi_web_extension_path()
    web = web_extension or default_web
    command = [
        binary,
        "--mode", "json",
        "--print",
        "--no-session",
        "--approve",
        "--no-context-files",
        "--no-skills",
        "--no-prompt-templates",
        "--no-themes",
        "--no-extensions",
        "--extension", extension or pi_extension_path(),
        *(["--extension", web] if web else []),
    ]
    if contract_file:
        command.extend(["--append-system-prompt", contract_file])
    if skills_dir:
        command.extend(["--skill", skills_dir])
    command.extend([
        "--tools", "read,search_arxiv_theorems,read_paper_source" + (",web_search" if web else ""),
        "--model", model,
        "--thinking", thinking,
        prompt,
    ])
    return command


def pi_author_offline_command(
    binary: str,
    model: str,
    thinking: str,
    *,
    json_mode: bool = False,
) -> List[str]:
    """Build a context-free, tool-free Pi artifact-authoring call.

    The assembled prompt is intentionally supplied over stdin by the caller.
    With ``json_mode=True``, Pi emits JSONL events so callers can verify
    ``stopReason == "stop"`` and detect silent output truncation.
    """

    return [
        binary,
        *(["--mode", "json"] if json_mode else []),
        "--print",
        "--no-session",
        "--no-tools",
        "--no-context-files",
        "--no-skills",
        "--no-extensions",
        "--no-prompt-templates",
        "--no-themes",
        "--model", model,
        "--thinking", thinking,
    ]


def pi_consult_command(
    binary: str,
    model: str,
    thinking: str,
    system_prompt: str,
    *,
    web: bool = False,
    web_extension: Optional[str] = None,
) -> List[str]:
    """Build an isolated JSON-mode Pi call for strategic consults.

    The caller sends the elaboration on stdin and validates JSON events so an
    assistant error cannot be mistaken for a successful consultation.

    With ``web=True`` the only addition is the required web-search extension and
    its single ``web_search`` tool (same surface as the networked verifier's
    search, without ``read`` or any Danus tool). Skills, context files, sessions
    and every other extension stay disabled. A missing/invalid web-search
    configuration raises rather than silently dropping the tool.
    """

    command = [
        binary,
        "--mode", "json",
        "--print",
        "--no-session",
        *(["--approve"] if web else ["--no-tools"]),
        "--no-context-files",
        "--no-skills",
        "--no-extensions",
    ]
    if web:
        command.extend(["--extension", web_extension or pi_web_extension_path()])
    command.extend([
        "--no-prompt-templates",
        "--no-themes",
        *(["--tools", "web_search"] if web else []),
        "--system-prompt", system_prompt,
        "--model", model,
        "--thinking", thinking,
    ])
    return command


def pi_author_networked_command(
    binary: str,
    model: str,
    thinking: str,
    *,
    extension: Optional[str] = None,
    web_extension: Optional[str] = None,
    json_mode: bool = False,
) -> List[str]:
    """Build the isolated reference verifier with an explicit read-only surface."""

    default_web = pi_web_extension_path()
    web_extension = web_extension or default_web
    extensions = [extension or pi_extension_path()]
    tools = ["search_arxiv_theorems", "read_paper_source"]
    if web_extension:
        extensions.append(web_extension)
        tools.append("web_search")
    command = [
        binary,
        *(["--mode", "json"] if json_mode else []),
        "--print",
        "--no-session",
        "--approve",
        "--no-context-files",
        "--no-skills",
        "--no-extensions",
    ]
    for path in extensions:
        command.extend(["--extension", path])
    command.extend([
        "--no-prompt-templates",
        "--no-themes",
        "--tools", ",".join(tools),
        "--model", model,
        "--thinking", thinking,
    ])
    return command


def _required(value: Optional[str], field: str, profile: str) -> str:
    if value is None:
        raise ValueError(f"{field} is required for execution profile {profile}")
    return value


def build_command(
    profile: ExecutionProfile,
    *,
    binary: Optional[str] = None,
    model: Optional[str] = None,
    thinking: Optional[str] = None,
    workdir: Optional[str] = None,
    prompt: Optional[str] = None,
    mcp_config: Optional[str] = None,
    backend: str = CODEX,
    extension: Optional[str] = None,
    web_extension: Optional[str] = None,
    json_mode: bool = False,
    contract_file: Optional[str] = None,
    skills_dir: Optional[str] = None,
) -> List[str]:
    """Build a harness command for one explicit execution profile.

    Prompt transport and privilege flags live here rather than in the execution
    sites. Codex and Pi command builders share this profile API.
    """

    if profile not in EXECUTION_PROFILES:
        raise ValueError(f"unknown execution profile: {profile}")

    if backend not in (CODEX, PI):
        raise ValueError(f"unknown harness backend: {backend}")
    resolved_binary = binary or resolve_binary(backend)
    resolved_model = model or resolve_model()
    resolved_thinking = thinking or resolve_thinking()

    if backend == PI:
        if profile == WORKER_JSON:
            _required(workdir, "workdir", profile)
            return pi_worker_command(
                resolved_binary, resolved_model, resolved_thinking,
                _required(prompt, "prompt", profile), extension=extension,
                web_extension=web_extension,
                contract_file=contract_file, skills_dir=skills_dir,
            )
        if profile == VERIFIER_TEXT:
            _required(workdir, "workdir", profile)
            return pi_verifier_command(
                resolved_binary, resolved_model, resolved_thinking,
                _required(prompt, "prompt", profile), extension=extension,
                web_extension=web_extension,
                contract_file=contract_file, skills_dir=skills_dir,
            )
        if profile == AUTHOR_OFFLINE_TEXT:
            return pi_author_offline_command(
                resolved_binary, resolved_model, resolved_thinking,
                json_mode=json_mode,
            )
        return pi_author_networked_command(
            resolved_binary, resolved_model, resolved_thinking,
            extension=extension, web_extension=web_extension,
            json_mode=json_mode,
        )

    if profile == WORKER_JSON:
        tail = (
            "-C",
            _required(workdir, "workdir", profile),
            "--skip-git-repo-check",
            "--dangerously-bypass-approvals-and-sandbox",
            _required(prompt, "prompt", profile),
        )
    elif profile == VERIFIER_TEXT:
        tail = (
            "-C",
            _required(workdir, "workdir", profile),
            "--skip-git-repo-check",
            "-c",
            _required(mcp_config, "mcp_config", profile),
            "--dangerously-bypass-approvals-and-sandbox",
            _required(prompt, "prompt", profile),
        )
    elif profile == AUTHOR_OFFLINE_TEXT:
        tail = (
            "--sandbox",
            "read-only",
            "--skip-git-repo-check",
            "-",
        )
    else:  # AUTHOR_NETWORKED_TEXT
        tail = (
            "-c",
            _required(mcp_config, "mcp_config", profile),
            "--config",
            "tools.web_search=true",
            "--dangerously-bypass-approvals-and-sandbox",
            "--skip-git-repo-check",
            "-",
        )

    return codex_exec_command(
        resolved_binary,
        resolved_model,
        resolved_thinking,
        *tail,
    )
