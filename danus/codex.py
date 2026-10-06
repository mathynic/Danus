"""Compatibility shim for the pre-migration ``danus.codex`` public API.

New execution sites use :mod:`danus.harness`. These aliases preserve existing
imports while Codex remains the active backend.
"""

from __future__ import annotations

from . import harness

DEFAULT_MODEL = harness.DEFAULT_MODEL
DEFAULT_EFFORT = harness.DEFAULT_EFFORT

resolve_bin = harness.resolve_binary
model = harness.resolve_model
effort = harness.resolve_thinking
subprocess_env = harness.subprocess_environment
exec_cmd = harness.codex_exec_command

__all__ = [
    "DEFAULT_MODEL",
    "DEFAULT_EFFORT",
    "resolve_bin",
    "model",
    "effort",
    "subprocess_env",
    "exec_cmd",
]
