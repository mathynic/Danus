"""Project/worker scaffolding + detached loop launch.

``do_new`` writes the on-disk layout a project needs; ``spawn_loop`` launches a
worker's outer loop detached in its own process group. Both are libraries the
``danus`` CLI verbs (``danus.orchestration``) call — kept here beside the loop +
layout so the file names and launch mechanism live in one place.

New worker homes are harness-neutral: Pi receives its MCP extension, role, model,
and thinking controls from the launcher rather than generated per-worker config.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

from danus import harness

from . import layout as L

# Newly created projects use the coverage-preserving TypeSafe/BM25 retriever.
# Existing projects remain on the legacy path unless they add this project file.
_DEFAULT_RECALL_CONFIG = {
    "version": "progressive-hybrid-v2",
    "enabled": True,
}

# --------------------------------------------------------------------------- #
# atomic file helpers                                                         #
# --------------------------------------------------------------------------- #

def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def symlink(target: Path, link: Path) -> None:
    """Create one required scaffold link, failing visibly if it is unusable."""
    try:
        resolved_target = target.resolve(strict=True)
    except OSError as exc:
        raise RuntimeError(f"required worker scaffold target is missing: {target}") from exc
    if link.is_symlink():
        try:
            if link.resolve(strict=True) == resolved_target:
                return
        except OSError:
            pass
        raise RuntimeError(f"worker scaffold link is broken or points elsewhere: {link}")
    if link.exists():
        raise RuntimeError(f"worker scaffold path exists but is not a symlink: {link}")
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(resolved_target, link, target_is_directory=resolved_target.is_dir())
    except OSError as exc:
        raise RuntimeError(f"could not create required worker scaffold link {link}") from exc


def _role_values(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def ensure_problem_link(wl: "L.WorkerLayout") -> bool:
    """Link the project's ``PROBLEM.md`` into the worker home when it exists.

    Workers can then read ``PROBLEM.md`` directly inside their workspace
    without traversing parent directories. Never overwrites a regular file;
    returns True if a symlink is present and valid after the call.
    """
    target = wl.project_dir / "PROBLEM.md"
    if not target.is_file():
        return False
    link = wl.dir / "PROBLEM.md"
    resolved_target = target.resolve()
    if link.is_symlink():
        try:
            if link.resolve(strict=True) == resolved_target:
                return True
        except OSError:
            pass
        link.unlink(missing_ok=True)
    elif link.exists():
        return False
    try:
        os.symlink(resolved_target, link)
        return True
    except OSError:
        return False


def upgrade_worker_home(wl: "L.WorkerLayout") -> Dict[str, object]:
    """Make an existing worker home Pi-ready without touching truth or memory.

    Existing .codex directories are deliberately retained for rollback. A
    legacy REASONING_EFFORT value is copied to THINKING when needed.
    """
    if not wl.dir.is_dir():
        raise SystemExit(f"worker does not exist: {wl.dir}")
    wl.local_memory.mkdir(exist_ok=True)
    wl.logs.mkdir(exist_ok=True)
    symlink(L.worker_md(), wl.dir / "AGENTS.md")
    symlink(L.worker_skills_dir(), wl.dir / ".agents" / "skills")
    ensure_problem_link(wl)
    values = _role_values(wl.role)
    changed = False
    if "THINKING" not in values:
        thinking = values.get("REASONING_EFFORT") or values.get("ROLE") or "high"
        old_text = wl.role.read_text(encoding="utf-8") if wl.role.exists() else ""
        separator = "" if not old_text or old_text.endswith("\n") else "\n"
        atomic_write(wl.role, old_text + separator + f"THINKING={thinking}\n")
        changed = True
    return {
        "worker": f"{wl.project}/{wl.name}",
        "role_updated": changed,
        "legacy_codex_retained": wl.codex_config.exists(),
    }


def upgrade_target(target: str) -> List[Dict[str, object]]:
    """Upgrade one worker or every worker in a project in place."""
    dirs = L.target_worker_dirs(target)
    if not dirs:
        raise SystemExit(f"no workers for target {target!r}")
    return [upgrade_worker_home(L.WorkerLayout(path)) for path in dirs]


_TASK_PLACEHOLDER = (
    "# Task\n\n(unassigned — the main agent writes your assignment here via "
    "`danus assign`; you read this file at the start of every round)\n"
)


def _default_model(role: str, worker: Optional[str] = None) -> str:
    """Resolve a per-worker model, then worker-class model, then legacy default."""

    if worker:
        worker_env = f"DANUS_PI_WORKER_{worker.upper()}_MODEL"
        assigned = os.environ.get(worker_env)
        if assigned:
            return assigned

    env_name = f"DANUS_PI_{role.upper()}_MODEL"
    return os.environ.get(env_name) or harness.resolve_model()


def _model_override(model: Optional[str]) -> Optional[str]:
    """Normalize the optional project-wide model override.

    ``per-role`` is a project metadata label, not a Pi model identifier. Treat
    it as an explicit request for the configured role-specific models.
    """
    if model is None:
        return None
    value = model.strip()
    if not value or value.lower() == "per-role":
        return None
    return value


def _default_thinking(role: str, worker: Optional[str] = None) -> str:
    if worker:
        worker_env = f"DANUS_PI_WORKER_{worker.upper()}_THINKING"
        assigned = os.environ.get(worker_env)
        if assigned:
            return assigned
    return os.environ.get(f"DANUS_PI_{role.upper()}_THINKING") or role


# --------------------------------------------------------------------------- #
# do_new — scaffold a project                                                 #
# --------------------------------------------------------------------------- #

def do_new(project: str, roles: str = "high:3",
           model: Optional[str] = None) -> Dict:
    """Scaffold a project dir + one worker home per role. Refuses to clobber an
    existing project dir (no silent overwrite of a live fact graph). Returns
    ``{"project_dir", "workers"}``."""
    pdir = L.project_dir(project)
    if pdir.exists():
        raise SystemExit(f"project already exists: {pdir} (pick another name or remove it)")
    # Validate required shared assets before creating a partial project tree.
    for required in (L.worker_md(), L.worker_skills_dir()):
        try:
            required.resolve(strict=True)
        except OSError as exc:
            raise RuntimeError(f"required worker scaffold target is missing: {required}") from exc
    role_pairs = L.parse_roles(roles)
    model_override = _model_override(model)

    L.workers_dir(project).mkdir(parents=True, exist_ok=True)
    (pdir / "global_memory").mkdir(exist_ok=True)
    (pdir / "fact_graph").mkdir(exist_ok=True)

    created: List[str] = []
    for worker, base in role_pairs:
        worker_model = model_override or _default_model(base, worker)
        worker_thinking = _default_thinking(base, worker)
        wl = L.WorkerLayout(L.worker_dir(project, worker))
        wl.local_memory.mkdir(parents=True, exist_ok=True)
        wl.logs.mkdir(exist_ok=True)

        # static contract + skills (symlinks stay in sync with the repo)
        symlink(L.worker_md(), wl.dir / "AGENTS.md")
        (wl.dir / ".agents").mkdir(exist_ok=True)
        symlink(L.worker_skills_dir(), wl.dir / ".agents" / "skills")
        ensure_problem_link(wl)

        atomic_write(wl.task, _TASK_PLACEHOLDER)
        atomic_write(wl.role,
                     f"MODEL={worker_model}\nTHINKING={worker_thinking}\n"
                     f"ROLE={base}\nDANUS_AUTHOR={worker}\n")
        atomic_write(wl.status,
                     json.dumps({"worker": worker, "state": "created", "round": 0,
                                 "harness": harness.PI, "model": worker_model,
                                 "thinking": worker_thinking}, indent=2))
        created.append(worker)

    meta = {"name": project, "model": model_override or "per-role", "roles": roles,
            "workers": created}
    atomic_write(pdir / "project.json", json.dumps(meta, ensure_ascii=False, indent=2))
    atomic_write(pdir / ".danus-recall.json",
                 json.dumps(_DEFAULT_RECALL_CONFIG, ensure_ascii=False, indent=2))
    return {"project_dir": str(pdir), "workers": created}


# --------------------------------------------------------------------------- #
# spawn_loop — detached launch of one worker's outer loop                     #
# --------------------------------------------------------------------------- #

def spawn_loop(wdir: Path, max_rounds: Optional[int] = None) -> int:
    """Launch ``python -m danus.execution <wdir>`` detached in its own process
    group (``start_new_session=True``) so ``danus stop --force`` can ``killpg``
    the loop *and* its in-flight Pi/MCP children. Returns the child pid."""
    wl = L.WorkerLayout(wdir)
    wl.logs.mkdir(parents=True, exist_ok=True)
    logf = open(wl.logs / "loop.log", "a", encoding="utf-8")
    child_env = None
    if max_rounds is not None:
        child_env = os.environ.copy()
        child_env["DANUS_MAX_ROUNDS"] = str(max_rounds)
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "danus.execution", str(wdir)],
            stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            start_new_session=True, env=child_env,
        )
    finally:
        logf.close()
    return proc.pid
