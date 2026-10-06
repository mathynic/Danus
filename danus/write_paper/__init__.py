"""danus.write_paper — the write-paper MCP service.

Wraps the three paper roles (writer / reviser / auditor) behind role-gated MCP
tools so the main agent invokes them with structured args: the large bytes
(style guide + fact-graph content) are assembled inside the tool and never enter
the main agent's context, and each role's Pi process runs isolated by construction.

See ``assemble.build_prompt`` (the deterministic per-role assembler),
``danus.authoring.driver.run_agent`` (the shared one-shot Pi driver), and
``server.build_app`` (the FastMCP app: paper_write / reference_audit / paper_revise).
Run as ``python -m danus.write_paper``.
"""

from __future__ import annotations

from danus.authoring.driver import run_agent, run_codex

from .assemble import build_prompt
from .server import build_app

__all__ = ["build_prompt", "run_agent", "run_codex", "build_app"]
