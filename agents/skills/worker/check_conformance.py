#!/usr/bin/env python3
"""Conformance check for the worker proving skills and worker contract.

Asserts, for every skill folder next to this script (and ``agents/contracts/worker.md``):
  1. SKILL.md exists and opens with a valid YAML frontmatter block
     (`---` ... `---`) carrying at least `name` and `description`.
  2. The frontmatter `name` equals the folder name.
  3. No main-only gateway/authoring tool is referenced.
  4. No stale Codex-era syntax (`$skill-name`, `Codex built-in`, `GPT-5.5-pro`,
     `verify_proof_service`, `being reconciled`) or legacy pre-Danus channel
     names (`immediate_conclusions`, `toy_examples`, `failed_paths`,
     `branch_states`) remain.
  5. No direct relative `fact_graph/facts/` or manual `downloads/` instructions
     contradict the workspace boundary and `read_paper_source` / `fact_open`.
  6. Key modern tools appear in the skills that own them.

Exit 0 = all skills and contract conform; exit 1 = at least one problem (printed).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
WORKER_CONTRACT = REPO_ROOT / "agents" / "contracts" / "worker.md"

# The nine installable skill folders.
SKILLS = [
    "query-memory",
    "search-math-results",
    "obtain-immediate-conclusions",
    "construct-toy-examples",
    "construct-counterexamples",
    "propose-subgoal-decomposition-plans",
    "direct-proving",
    "identify-key-failures",
    "verify-proof",
]

# Main-only gateway / authoring tools a worker must NOT reference.
FORBIDDEN_TOOLS = {
    "fact_revoke",
    "paper_write",
    "paper_revise",
    "paper_subgraph",
    "paper_verify_math",
    "reference_audit",
    "reference_verify",
    "summary_write",
}

FORBIDDEN_TOOL_RE = re.compile(
    r"\b(" + "|".join(sorted(FORBIDDEN_TOOLS)) + r")\b"
)

STALE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Codex-era $skill syntax", re.compile(r"\$[a-z][a-z0-9-]+")),
    ("Codex built-in web search", re.compile(r"Codex built-in", re.IGNORECASE)),
    ("legacy verify_proof_service", re.compile(r"\bverify_proof_service\b")),
    ("hardcoded GPT-5.5-pro", re.compile(r"GPT-5\.5-pro", re.IGNORECASE)),
    ("stale reconciliation note", re.compile(r"being reconciled", re.IGNORECASE)),
    (
        "legacy pre-Danus channel name",
        re.compile(r"\b(immediate_conclusions|toy_examples|failed_paths|branch_states)\b"),
    ),
    ("direct relative fact_graph/facts/ read", re.compile(r"fact_graph/facts/")),
    ("manual downloads/ PDF workflow", re.compile(r"\bdownloads/")),
]

REQUIRED_SKILL_TOKENS: dict[str, tuple[str, ...]] = {
    "search-math-results": ("search_arxiv_theorems", "read_paper_source", "web_search"),
    "query-memory": ("gm_search", "fact_search", "fact_open", "cursor"),
    "verify-proof": ("fact_submit", "fact_search", "fact_open", "external_refs"),
}


def parse_frontmatter(text: str) -> dict[str, str] | None:
    """Return {name, description, ...} from a leading `---`...`---` block, or None."""
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end == -1:
        return None
    block = text[3:end].strip("\n")
    fields: dict[str, str] = {}
    for line in block.splitlines():
        if ":" in line and not line.startswith(" "):
            key, _, val = line.partition(":")
            fields[key.strip()] = val.strip()
    return fields


def _check_body(label: str, body: str) -> list[str]:
    problems: list[str] = []
    for token in sorted(set(FORBIDDEN_TOOL_RE.findall(body))):
        problems.append(f"{label}: references forbidden (main-only) tool {token!r}")
    for desc, pat in STALE_PATTERNS:
        matches = sorted(set(pat.findall(body)))
        if matches:
            problems.append(f"{label}: contains {desc}: {matches[:5]}")
    return problems


def check_skill(folder: str) -> list[str]:
    problems: list[str] = []
    skill_dir = HERE / folder
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return [f"{folder}: SKILL.md missing"]

    text = skill_md.read_text(encoding="utf-8")
    fm = parse_frontmatter(text)
    if fm is None:
        problems.append(f"{folder}: no valid YAML frontmatter block")
        return problems
    if "name" not in fm:
        problems.append(f"{folder}: frontmatter missing `name`")
    elif fm["name"] != folder:
        problems.append(f"{folder}: frontmatter name {fm['name']!r} != folder name")
    if not fm.get("description"):
        problems.append(f"{folder}: frontmatter missing `description`")

    end = text.find("\n---", 3)
    body = text[end + 4:] if end != -1 else text
    problems.extend(_check_body(folder, body))

    for required in REQUIRED_SKILL_TOKENS.get(folder, ()):
        if required not in body:
            problems.append(f"{folder}: missing required modern tool/field {required!r}")
    return problems


def check_contract() -> list[str]:
    if not WORKER_CONTRACT.is_file():
        return [f"worker.md missing at {WORKER_CONTRACT}"]
    body = WORKER_CONTRACT.read_text(encoding="utf-8")
    problems = _check_body("worker.md", body)
    for required in ("PROBLEM.md", "fact_search", "fact_open", "read_paper_source", "web_search", "external_refs"):
        if required not in body:
            problems.append(f"worker.md: missing required reference {required!r}")
    return problems


def check_all() -> list[str]:
    all_problems: list[str] = []
    for folder in SKILLS:
        all_problems.extend(check_skill(folder))
    all_problems.extend(check_contract())
    on_disk = {
        p.name
        for p in HERE.iterdir()
        if p.is_dir() and (p / "SKILL.md").is_file()
    }
    for extra in sorted(on_disk - set(SKILLS)):
        all_problems.append(f"{extra}: unexpected skill folder (not in the 9)")
    for missing in sorted(set(SKILLS) - on_disk):
        all_problems.append(f"{missing}: expected skill folder missing")
    return all_problems


def main() -> int:
    all_problems = check_all()
    if all_problems:
        print("CONFORMANCE FAILED:")
        for p in all_problems:
            print(f"  - {p}")
        return 1
    print(f"OK: all {len(SKILLS)} worker skills and worker.md conform "
          f"(frontmatter valid, no main-only tools, no Codex/legacy drift).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
