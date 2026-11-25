"""Deterministic prompt assembler for the human-summary report writer.

Pure functions: read the fixed writer prompt, the project's verbatim
``PROBLEM.md``, a scrubbed subset of ``fact_graph/glossary.json``, and a
**scrubbed** bundle of the project's verified facts, then concatenate them into
one prompt string with explicit section delimiters. No Pi call, no network, no
writes — everything here is testable in isolation.

The load-bearing property this module enforces:

  The report writer (and two-phase selector) runs ISOLATED and must never see
  pipeline identifiers or machinery. Frontmatter is stripped AND inline body
  references to 16-hex ``fact_id``s, ``fact_*`` slugs, and system terms
  (``master_guidance``, ``fact_submit``, ``global memory``, ``predecessors``,
  ``verifier``, ``worker``) are rewritten to neutral mathematical prose
  (e.g. ``Result 12``) before reaching the model.

Overflow protection (3-tier):
  1. Single-pass when the full scrubbed prompt fits within
     ``DANUS_HUMAN_SUMMARY_CHAR_BUDGET`` (default 400,000 chars).
  2. Curated pass when the caller supplies explicit ``fact_ids`` (those in full;
     direct predecessors as statements only).
  3. Two-phase isolated selector -> writer when the full bundle exceeds budget:
     Phase 1 sees a compact scrubbed statements-only catalog (sliced into
     batches if even statements exceed budget) and picks ``essential_results``
     (full proofs) + ``supporting_results`` (statements only) for Phase 2.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from danus.authoring.common import body_sections, read_fixed, read_project, section
from danus.core import FactGraph

# danus/human_summary/assemble.py -> repo root is two parents up; the default skill
# dir is the shipped human-summary writer prompt assets.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_SKILL_DIR = _REPO_ROOT / "agents" / "skills" / "human-summary"

WRITER_PROMPT_REL = "REPORT_WRITER_PROMPT.md"
DEFAULT_CHAR_BUDGET = 400_000
_GLOSSARY_CHAR_CAP = 20_000

_HEX_ID_RE = re.compile(r"\b(?=[0-9a-f]{0,15}[a-f])[0-9a-f]{16}\b")
_LABELED_DEC_ID_RE = re.compile(
    r"(?i)\b(?:fact(?:_id|\s+id)?|hash(?:\s+prefix)?)\s*[:=#]?\s*[\"'`]?[0-9]{16}[\"'`]?\b"
)
_FACT_SLUG_RE = re.compile(r"(?i)\bfact_[a-z0-9_]+\b")
_MACHINERY_SCRUBS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?im)^(\s*)author:"), r"\1attribution:"),
    (re.compile(r"(?i)\bmaster_guidance\b"), "strategic plan"),
    (re.compile(r"(?i)\bfact_submit\b"), "verification step"),
    (re.compile(r"(?i)\bglobal memory\b"), "shared notes"),
    (re.compile(r"(?i)\bpredecessors\b"), "dependencies"),
    (re.compile(r"(?i)\bverifier\b"), "proof check"),
    (re.compile(r"(?i)\bworker\b"), "proof branch"),
)
_STATEMENT_SECTION_RE = re.compile(r"(?is)##\s*statement\s*\n(.*?)(?=\n##\s|\Z)")


# --------------------------------------------------------------------------- #
# config resolution (env read at CALL time — testable / reconfigurable)       #
# --------------------------------------------------------------------------- #

def skill_dir() -> Path:
    """The operator-editable skill dir holding the fixed writer prompt.
    ``DANUS_HUMAN_SUMMARY_SKILL_DIR`` (env) wins; default is the shipped skill."""
    override = os.environ.get("DANUS_HUMAN_SUMMARY_SKILL_DIR", "")
    return Path(override) if override else _DEFAULT_SKILL_DIR


def char_budget() -> int:
    """Maximum prompt characters for a single-pass report writer call.
    ``DANUS_HUMAN_SUMMARY_CHAR_BUDGET`` (env, read at call time) wins;
    non-positive / unparseable values fall back to ``DEFAULT_CHAR_BUDGET``."""
    raw = os.environ.get("DANUS_HUMAN_SUMMARY_CHAR_BUDGET", "").strip()
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_CHAR_BUDGET
    return n if n > 0 else DEFAULT_CHAR_BUDGET


# --------------------------------------------------------------------------- #
# section helpers                                                             #
# --------------------------------------------------------------------------- #

def _read_fixed(rel: str) -> str:
    """Read a fixed skill file **verbatim, in full** from the human-summary skill
    dir (thin wrapper over ``authoring.common.read_fixed`` binding ``skill_dir()``)."""
    return read_fixed(skill_dir(), rel)


def _read_project(project_dir: Path, rel: str) -> str:
    """Read a required per-project file verbatim; fail loudly if missing."""
    return read_project(project_dir, rel)


# --------------------------------------------------------------------------- #
# inline scrubbing + glossary                                                 #
# --------------------------------------------------------------------------- #

def _body_sections(raw: str) -> str:
    """Strip YAML frontmatter via the shared ``authoring.common.body_sections``."""
    return body_sections(raw)


def scrub_math_body(text: str, id_to_label: Optional[Dict[str, str]] = None) -> str:
    """Scrub inline ``fact_id``s, ``fact_*`` slugs, and pipeline machinery terms
    from fact body text while preserving all mathematics and bare decimal values."""
    if not text:
        return ""
    out = text
    mapping = id_to_label or {}
    if mapping:
        # Replace known 16-hex ids (absorbing a redundant leading "fact "/"Fact ").
        def _replace_known(match: re.Match[str]) -> str:
            fid = match.group("id").lower()
            label = mapping.get(fid)
            if label:
                return label
            return match.group(0)

        out = re.sub(
            r"(?i)(?:\bfact\s+)?`?(?<![0-9a-f])(?P<id>[0-9a-f]{16})(?![0-9a-f])`?",
            _replace_known,
            out,
        )

    # Replace any remaining dangling 16-hex id (requiring >=1 hex letter so pure
    # 16-digit decimal math values are untouched) and explicitly labelled decimal ids.
    out = _LABELED_DEC_ID_RE.sub("an earlier result", out)
    out = _HEX_ID_RE.sub("an earlier result", out)
    out = _FACT_SLUG_RE.sub("an earlier result", out)

    for pat, repl in _MACHINERY_SCRUBS:
        out = pat.sub(repl, out)
    return out


def extract_statement(raw: str, id_to_label: Optional[Dict[str, str]] = None) -> str:
    """Extract only the scrubbed ``## statement`` body of a fact file."""
    body = _body_sections(raw)
    m = _STATEMENT_SECTION_RE.search(body)
    stmt = m.group(1).strip() if m else body.strip()
    return scrub_math_body(stmt, id_to_label)


def project_glossary(
    project_dir: Path,
    referenced_text: str,
    id_to_label: Optional[Dict[str, str]] = None,
    max_chars: int = _GLOSSARY_CHAR_CAP,
) -> str:
    """Return a scrubbed markdown bullet list of project glossary entries from
    ``fact_graph/glossary.json`` relevant to ``referenced_text`` (empty if none)."""
    gpath = Path(project_dir) / "fact_graph" / "glossary.json"
    if not gpath.is_file():
        return ""
    try:
        data = json.loads(gpath.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return ""
    if not isinstance(data, dict) or not data:
        return ""

    entries: List[Tuple[str, str]] = []
    for sym, defn in sorted(data.items(), key=lambda kv: str(kv[0])):
        s = str(sym).strip()
        d = scrub_math_body(str(defn).strip(), id_to_label)
        if not s or not d:
            continue
        entries.append((s, d))
    if not entries:
        return ""

    # Include all entries when the glossary is compact; otherwise filter to
    # symbols actually referenced in the selected bundle.
    all_lines = [f"- **{s}**: {d}" for s, d in entries]
    if sum(len(line) + 1 for line in all_lines) <= 4000:
        selected = all_lines
    else:
        selected = [f"- **{s}**: {d}" for s, d in entries if s in referenced_text]
    if not selected:
        return ""

    kept: List[str] = []
    used = 0
    for line in selected:
        if used + len(line) + 1 > max_chars:
            break
        kept.append(line)
        used += len(line) + 1
    return "\n".join(kept) + "\n" if kept else ""


# --------------------------------------------------------------------------- #
# topological ordering + catalog                                              #
# --------------------------------------------------------------------------- #

def _depth(fg: FactGraph, fid: str, cache: Dict[str, int]) -> int:
    """Longest predecessor chain ending at ``fid`` (leaves = 0). Memoized;
    tolerant of cycles (should not occur in a verified DAG) via a visiting set."""
    if fid in cache:
        return cache[fid]
    cache[fid] = 0  # break cycles: treat a back-edge as depth 0
    preds = fg.predecessors(fid)
    d = 0 if not preds else 1 + max(_depth(fg, p, cache) for p in preds)
    cache[fid] = d
    return d


def _in_degree(fg: FactGraph, ids: List[str]) -> Dict[str, int]:
    """How many facts (among ``ids``) name each fact as a direct predecessor."""
    deg: Dict[str, int] = {fid: 0 for fid in ids}
    for fid in ids:
        for p in fg.predecessors(fid):
            if p in deg:
                deg[p] += 1
    return deg


def _ordered_load_bearing(fg: FactGraph) -> List[str]:
    """Every verified fact, topologically ordered (predecessors before the facts
    that depend on them). Ranking by dependency depth + in-degree decides the
    tie-break within a topological level so the load-bearing results lead."""
    ids = fg.list()
    if not ids:
        return []
    depth_cache: Dict[str, int] = {}
    depth = {fid: _depth(fg, fid, depth_cache) for fid in ids}
    indeg = _in_degree(fg, ids)
    id_set = set(ids)
    preds_in = {fid: [p for p in fg.predecessors(fid) if p in id_set] for fid in ids}
    placed: set = set()
    ordered: List[str] = []
    remaining = set(ids)
    while remaining:
        ready = [fid for fid in remaining if all(p in placed for p in preds_in[fid])]
        if not ready:  # a cycle (should not happen) — append deterministically
            ready = sorted(remaining)
        ready.sort(key=lambda f: (-depth[f], -indeg[f], f))
        chosen = ready[0]
        ordered.append(chosen)
        placed.add(chosen)
        remaining.discard(chosen)
    return ordered


def statements_catalog(project_dir: Path) -> Tuple[List[str], List[Dict[str, Any]], Dict[str, str]]:
    """Build the topologically ordered, fully-scrubbed catalog for ``project_dir``.

    Returns ``(ordered_ids, entries, id_to_label)`` where each entry has
    ``index`` (1-based), ``fact_id``, ``depth``, ``in_degree``, ``pred_indices``,
    ``statement`` (scrubbed statement only), and ``full_body`` (scrubbed full
    body sections).
    """
    fg = FactGraph(Path(project_dir))
    ids = _ordered_load_bearing(fg)
    if not ids:
        return [], [], {}
    id_to_index = {fid: idx for idx, fid in enumerate(ids, start=1)}
    id_to_label = {fid.lower(): f"Result {idx}" for idx, fid in enumerate(ids, start=1)}
    depth_cache: Dict[str, int] = {}
    depth = {fid: _depth(fg, fid, depth_cache) for fid in ids}
    indeg = _in_degree(fg, ids)

    entries: List[Dict[str, Any]] = []
    for idx, fid in enumerate(ids, start=1):
        raw = fg.get_raw(fid) or ""
        preds = sorted(id_to_index[p] for p in fg.predecessors(fid) if p in id_to_index)
        entries.append({
            "index": idx,
            "fact_id": fid,
            "depth": depth[fid],
            "in_degree": indeg[fid],
            "pred_indices": preds,
            "statement": extract_statement(raw, id_to_label),
            "full_body": scrub_math_body(_body_sections(raw), id_to_label),
        })
    return ids, entries, id_to_label


def fact_bundle(project_dir: Path) -> str:
    """The scrubbed fact bundle: each fact's body sections (statement / proof /
    intuition), id-free (including inline citations rewritten to ``Result N``),
    in topological dependency order."""
    _ids, entries, _labels = statements_catalog(Path(project_dir))
    if not entries:
        return "_(no verified results are available for this project yet)_\n"
    blocks = [f"--- Result {e['index']} ---\n{e['full_body']}" for e in entries]
    return "\n".join(blocks)


# --------------------------------------------------------------------------- #
# prompt builders (single-pass, curated, selector, selected)                  #
# --------------------------------------------------------------------------- #

def _prompt_header(project_dir: Path, language: str, focus: Optional[str] = None) -> List[str]:
    parts = [
        "You are the REPORT WRITER. Everything you need is embedded below; you have "
        "no filesystem to read and no tools. Write the human-facing progress report "
        "per the rules, from ONLY the problem statement and the scrubbed results "
        "below. You have no identifiers, no author names, and no system vocabulary "
        "— never invent or mention any.",
        f"\n\nReport language: {language}. Write the narrative in {language}; keep "
        "ALL standard mathematical terminology in English regardless (never a "
        "native-language calque for an established term) — see the register rule in "
        "the writer prompt. The mathematics is identical in any language.",
    ]
    if focus and focus.strip():
        parts.append(section("REPORT_FOCUS (editorial direction)", scrub_math_body(focus.strip())))
    parts.append(section(WRITER_PROMPT_REL, _read_fixed(WRITER_PROMPT_REL)))
    parts.append(section("PROBLEM.md (verbatim goal)", _read_project(project_dir, "PROBLEM.md")))
    return parts


def build_prompt(
    project_dir: Path,
    language: str = "English",
    focus: Optional[str] = None,
) -> str:
    """Assemble the isolated single-pass report writer's full prompt."""
    project_dir = Path(project_dir)
    _ids, entries, id_to_label = statements_catalog(project_dir)
    if not entries:
        bundle = "_(no verified results are available for this project yet)_\n"
    else:
        bundle = "\n".join(f"--- Result {e['index']} ---\n{e['full_body']}" for e in entries)
    parts = _prompt_header(project_dir, language, focus=focus)
    glossary_md = project_glossary(project_dir, bundle, id_to_label)
    if glossary_md:
        parts.append(section("PROJECT_GLOSSARY (symbol definitions)", glossary_md))
    parts.append(section("VERIFIED_RESULTS (scrubbed, id-free)", bundle))
    return "".join(parts)


def _format_catalog_line(entry: Dict[str, Any]) -> str:
    uses = ", ".join(f"Result {p}" for p in entry["pred_indices"]) if entry["pred_indices"] else "none"
    role = "frontier" if entry["in_degree"] == 0 else f"used by {entry['in_degree']}"
    return (
        f"[Result {entry['index']} | depth={entry['depth']} | {role} | uses: {uses}]\n"
        f"{entry['statement']}\n"
    )


def slice_catalog_batches(
    entries: Sequence[Dict[str, Any]],
    max_batch_chars: int,
) -> List[List[Dict[str, Any]]]:
    """Partition ``entries`` into deterministic batches whose formatted statement
    catalog fits under ``max_batch_chars`` (always at least 1 entry per batch)."""
    cap = max(1, int(max_batch_chars))
    batches: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    used = 0
    for entry in entries:
        line_len = len(_format_catalog_line(entry)) + 2
        if current and used + line_len > cap:
            batches.append(current)
            current = []
            used = 0
        current.append(entry)
        used += line_len
    if current:
        batches.append(current)
    return batches


def build_selector_prompt(
    project_dir: Path,
    entries: Sequence[Dict[str, Any]],
    *,
    focus: Optional[str] = None,
    batch_info: Optional[Tuple[int, int]] = None,
    target_essential: int = 30,
    target_supporting: int = 80,
) -> str:
    """Build the Phase 1 isolated selector prompt over a scrubbed statements-only
    catalog. Returns strict JSON selecting ``essential_results`` (for full proofs)
    and ``supporting_results`` (for statements-only context)."""
    project_dir = Path(project_dir)
    batch_note = (
        f" This is batch {batch_info[0]} of {batch_info[1]} of the full catalog."
        if batch_info is not None else ""
    )
    catalog_text = "\n".join(_format_catalog_line(e) for e in entries)
    parts = [
        "You are selecting the most mathematically important verified results for a "
        "human progress report so the report writer stays within its context window "
        "and focuses on load-bearing mathematics rather than minor/superseded lemmas."
        f"{batch_note}\n\n"
        "You have NO tools and NO filesystem access. Choose ONLY from the numbered "
        "results below:\n"
        f"- `essential_results`: up to {target_essential} integer result numbers whose "
        "FULL PROOFS are needed for detailed proof sketches (prioritize the strongest "
        "frontier theorems, key reductions, decisive impossibility results, and "
        "load-bearing spine lemmas; omit redundant variants and routine setup).\n"
        f"- `supporting_results`: up to {target_supporting} additional integer result "
        "numbers whose STATEMENTS ONLY provide helpful context, hypotheses, or "
        "approach-timeline milestones.\n\n"
        "Emit ONLY one JSON object with no prose:\n"
        '{"essential_results": [1, 2], "supporting_results": [3, 4]}',
    ]
    if focus and focus.strip():
        parts.append(section("REPORT_FOCUS (editorial direction)", scrub_math_body(focus.strip())))
    parts.append(section("PROBLEM.md (verbatim goal)", _read_project(project_dir, "PROBLEM.md")))
    parts.append(section("VERIFIED_STATEMENTS_CATALOG (scrubbed, statements only)", catalog_text))
    return "".join(parts)


def heuristic_select(
    entries: Sequence[Dict[str, Any]],
    char_budget_limit: int,
    *,
    max_essential: int = 35,
) -> Tuple[List[int], List[int]]:
    """Deterministic DAG-centrality fallback selector when Phase 1 LLM selection
    fails or returns invalid JSON. Prioritizes the deepest frontier results and
    the highest-in-degree structural spine lemmas within ``char_budget_limit``."""
    if not entries:
        return [], []
    by_idx = {e["index"]: e for e in entries}
    # Score combines depth (frontier progress) and in-degree (reused spine hubs).
    scored = sorted(
        entries,
        key=lambda e: (-(e["depth"] * 3 + min(e["in_degree"], 12) * 2 + (4 if e["in_degree"] == 0 else 0)), e["index"]),
    )
    essential: List[int] = []
    essential_set: set[int] = set()
    full_budget = max(2_000, int(char_budget_limit * 0.65))
    used_full = 0
    for e in scored:
        if len(essential) >= max_essential:
            break
        cost = len(e["full_body"]) + 40
        if essential and used_full + cost > full_budget:
            continue
        essential.append(e["index"])
        essential_set.add(e["index"])
        used_full += cost

    # Supporting: direct predecessors of essential results first, then remaining high-score results.
    supporting: List[int] = []
    supporting_set: set[int] = set()
    stmt_budget = max(1_000, int(char_budget_limit * 0.25))
    used_stmt = 0
    direct_preds: List[int] = []
    for idx in essential:
        for p in by_idx[idx]["pred_indices"]:
            if p not in essential_set and p not in supporting_set:
                direct_preds.append(p)
                supporting_set.add(p)
    ordered_candidates = direct_preds + [e["index"] for e in scored if e["index"] not in essential_set and e["index"] not in supporting_set]
    for idx in ordered_candidates:
        cost = len(by_idx[idx]["statement"]) + 40
        if supporting and used_stmt + cost > stmt_budget:
            continue
        supporting.append(idx)
        used_stmt += cost

    essential.sort()
    supporting.sort()
    return essential, supporting


def build_selected_prompt(
    project_dir: Path,
    entries: Sequence[Dict[str, Any]],
    essential_indices: Sequence[int],
    supporting_indices: Sequence[int],
    *,
    id_to_label: Optional[Dict[str, str]] = None,
    language: str = "English",
    focus: Optional[str] = None,
    budget: Optional[int] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Assemble a strictly budgeted writer prompt from chosen ``essential_indices``
    (full scrubbed proofs) and ``supporting_indices`` (scrubbed statements only).

    Greedily packs essential full proofs first (preserving topological order in
    the final output), then supporting statements, guaranteeing the emitted
    prompt stays within ``budget`` whenever at least one result fits."""
    project_dir = Path(project_dir)
    limit = budget if budget and budget > 0 else char_budget()
    by_idx = {e["index"]: e for e in entries}
    base_parts = _prompt_header(project_dir, language, focus=focus)
    overhead = sum(len(p) for p in base_parts) + 600
    avail = max(1_000, limit - overhead)

    # Deduplicate while preserving priority order.
    ess_ordered: List[int] = []
    seen_ess: set[int] = set()
    for i in essential_indices:
        if i in by_idx and i not in seen_ess:
            ess_ordered.append(i)
            seen_ess.add(i)

    sup_ordered: List[int] = []
    seen_sup: set[int] = set()
    for i in supporting_indices:
        if i in by_idx and i not in seen_ess and i not in seen_sup:
            sup_ordered.append(i)
            seen_sup.add(i)

    kept_ess: List[int] = []
    kept_sup: List[int] = []
    used = 0
    for idx in ess_ordered:
        block = f"--- Result {idx} ---\n{by_idx[idx]['full_body']}"
        if kept_ess and used + len(block) + 2 > avail:
            # If the full proof doesn't fit, demote to supporting statements list.
            if idx not in seen_sup:
                sup_ordered.insert(0, idx)
                seen_sup.add(idx)
            continue
        kept_ess.append(idx)
        used += len(block) + 2

    for idx in sup_ordered:
        block = f"--- Result {idx} (statement only) ---\n## statement\n{by_idx[idx]['statement']}\n"
        if used + len(block) + 2 > avail:
            continue
        kept_sup.append(idx)
        used += len(block) + 2

    kept_ess.sort()
    kept_sup.sort()

    ess_blocks = [f"--- Result {idx} ---\n{by_idx[idx]['full_body']}" for idx in kept_ess]
    sup_blocks = [
        f"--- Result {idx} (statement only) ---\n## statement\n{by_idx[idx]['statement']}\n"
        for idx in kept_sup
    ]
    full_section = "\n".join(ess_blocks) if ess_blocks else "_(no verified results selected)_\n"
    sup_section = "\n".join(sup_blocks)

    combined_math = full_section + "\n" + sup_section
    remaining_for_glossary = max(0, min(_GLOSSARY_CHAR_CAP, avail - used))
    glossary_md = (
        project_glossary(project_dir, combined_math, id_to_label, max_chars=remaining_for_glossary)
        if remaining_for_glossary >= 200 else ""
    )

    parts = list(base_parts)
    if glossary_md:
        parts.append(section("PROJECT_GLOSSARY (symbol definitions)", glossary_md))
    parts.append(section("VERIFIED_RESULTS (scrubbed, id-free)", full_section))
    if sup_section:
        parts.append(section("SUPPORTING_STATEMENTS (scrubbed, statements only for context)", sup_section))

    prompt = "".join(parts)
    stats = {
        "total_facts": len(entries),
        "full_proof_facts": len(kept_ess),
        "statement_only_facts": len(kept_sup),
        "omitted_facts": max(0, len(entries) - len(kept_ess) - len(kept_sup)),
        "prompt_chars": len(prompt),
        "budget_chars": limit,
    }
    return prompt, stats


def build_curated_prompt(
    project_dir: Path,
    fact_ids: Sequence[str],
    *,
    language: str = "English",
    focus: Optional[str] = None,
    budget: Optional[int] = None,
) -> Tuple[Optional[str], Dict[str, Any]]:
    """Build a curated writer prompt from caller-selected ``fact_ids`` (full
    proofs) plus their direct predecessors (statements only). Returns
    ``(None, {'unknown_fact_ids': [...]})`` when any id is missing."""
    project_dir = Path(project_dir)
    ids, entries, id_to_label = statements_catalog(project_dir)
    fid_to_idx = {fid: idx for idx, fid in enumerate(ids, start=1)}
    unknown = [fid for fid in fact_ids if fid not in fid_to_idx]
    if unknown:
        return None, {"unknown_fact_ids": unknown, "total_facts": len(entries)}

    ess_indices = [fid_to_idx[fid] for fid in fact_ids]
    ess_set = set(ess_indices)
    by_idx = {e["index"]: e for e in entries}
    sup_indices: List[int] = []
    for idx in ess_indices:
        for p in by_idx[idx]["pred_indices"]:
            if p not in ess_set and p not in sup_indices:
                sup_indices.append(p)
    prompt, stats = build_selected_prompt(
        project_dir,
        entries,
        ess_indices,
        sup_indices,
        id_to_label=id_to_label,
        language=language,
        focus=focus,
        budget=budget,
    )
    return prompt, stats
