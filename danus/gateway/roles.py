"""Role -> allowed-tools table — the permission skeleton of the whole system.

This is the single, first-class source of truth for separation of duties: which
MCP tools each agent role may even see. It is data (easy to audit / change), not
logic scattered across the server.

Invariants (load-bearing — see ARCHITECTURE.md §3):
  - ``main`` has NO ``fact_submit``: the orchestrator does no math and can never
    fabricate a fact.
  - ``verifier`` is read-only: only ``search_arxiv_theorems`` and
    ``read_paper_source`` (it reads the fact graph as files, writes nothing).
  - ``worker`` is the only role that can ``fact_submit`` (verifier-gated write).
All three roles get ``search_arxiv_theorems`` and ``read_paper_source``
(literature grounding + bounded primary-source inspection); ``worker`` and
``main`` additionally get ``fact_search`` and ``fact_open`` for verified facts.
The separately loaded Pi ``web_search`` extension mirrors literature access for
main, worker, and verifier profiles; it is intentionally not a Python gateway
tool and therefore does not appear in this table.
"""

from __future__ import annotations

from typing import Dict, List, Tuple

# All tools the gateway can expose (names must match the functions registered in
# server.py). Kept here so the role table and the implementation can't drift.
ALL_TOOLS: Tuple[str, ...] = (
    "gm_add",
    "gm_search",
    "fact_submit",
    "fact_search",
    "fact_open",
    "fact_revoke",
    "search_arxiv_theorems",
    "read_paper_source",
)

ROLE_TOOLS: Dict[str, Tuple[str, ...]] = {
    "worker": ("gm_add", "gm_search", "fact_submit", "fact_search", "fact_open", "search_arxiv_theorems", "read_paper_source"),
    "main": ("gm_add", "gm_search", "fact_search", "fact_open", "fact_revoke", "search_arxiv_theorems", "read_paper_source"),
    "verifier": ("search_arxiv_theorems", "read_paper_source"),
    "all": ALL_TOOLS,
}


def tools_for(role: str) -> List[str]:
    """The tool names a given role may use. An unknown / misconfigured role falls
    back to the most-restrictive read-only set (``verifier``), so a typo can never
    grant write access (fail-closed); the full set requires the explicit
    ``"all"`` key (dev use)."""
    return list(ROLE_TOOLS.get(role, ROLE_TOOLS["verifier"]))
