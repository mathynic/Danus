"""Run the danus gateway as a stdio MCP server: ``python -m danus.gateway``.

Role is taken from ``DANUS_ROLE`` (env). Launched by ``bin/danus-mcp`` (main) and
by the Pi danus-tools extension for main, worker, and verifier profiles. The
historical Codex configuration remains available as a rollback path.
"""

from .server import build_app

if __name__ == "__main__":
    build_app().run()
