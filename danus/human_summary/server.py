"""human-summary — the human-summary skill's MCP service (role-gated: main only).

Wraps the isolated report writer behind a hard-coded MCP tool so the main agent
gets a clean ``report.md`` **without ever authoring the prose itself and without
ever reading the fact files**. The large bytes (the writer prompt + the scrubbed
fact bundle) are assembled inside the tool (``assemble.py``) and never pass
through the main agent's context, and the writer's Pi process runs isolated by
construction (``danus.authoring.driver`` — empty cwd + fully-embedded prompt).

Three-tier overflow handling:
  1. ``single_pass`` — full scrubbed bundle fits within
     ``DANUS_HUMAN_SUMMARY_CHAR_BUDGET`` (default 400,000 chars).
  2. ``curated`` — caller supplies explicit ``fact_ids`` (full proofs for those,
     statements only for their direct predecessors).
  3. ``two_phase`` — when the full bundle exceeds budget, Phase 1 runs an
     isolated selector over a scrubbed statements-only catalog (batched if even
     statements exceed budget), falling back deterministically to DAG centrality
     if selector output is unparseable, and Phase 2 writes the report from the
     bounded high-signal bundle.

Honesty:
  - Drives Pi in JSONL mode (``json_mode=True``) when supported so truncated
    ``maxTokens`` / ``error`` / ``aborted`` completions are caught rather than
    accepted as ``ok``; plain-text outputs from mocked stubs remain compatible.
  - Strips an accidental outer markdown code fence before leak scanning.
  - Runs the regex LEAK CHECK backstop; any hit quarantines to
    ``report.leaky.md``, removes stale ``report.md``, and returns ``status="leak"``.
  - Writes a failure-isolated per-call diagnostic log under
    ``<project>/report/.runs/<utc>-summary_write/log.md``.
"""

from __future__ import annotations

import inspect
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from danus._mcp import FastMCP

from danus.authoring import driver
from danus.authoring.common import classify_outcome, resolve_project
from danus.authoring.common import leak_findings as _scan_leaks
from danus.core._util import utc_now

from . import assemble

_REPO_ROOT = Path(__file__).resolve().parents[2]
_FENCE_OPEN_RE = re.compile(r"^```[A-Za-z0-9_+-]*[ \t]*\n")

# LEAK CHECK — patterns that must NEVER appear in a human-facing report. Each is a
# tell that pipeline metadata or machinery vocabulary survived into the output.
_LEAK_PATTERNS = [
    # Bare decimal values are legitimate mathematics, not evidence of an id.
    # Require a hex letter for bare tokens; still catch digit-only ids when
    # explicitly labelled as pipeline metadata.
    (r"\b(?=[0-9a-f]{0,15}[a-f])[0-9a-f]{16}\b", "16-hex id (fact_id / hash prefix)"),
    (r"(?i)\b(?:fact(?:_id|\s+id)?|hash(?:\s+prefix)?)\s*[:=#]?\s*[\"'`]?\b[0-9]{16}\b",
     "16-hex id (explicitly labelled decimal token)"),
    (r"(?im)^\s*author:", "'author:' frontmatter line"),
    (r"(?i)\bpredecessors\b", "'predecessors' (frontmatter / DAG vocabulary)"),
    (r"(?i)\bfact_[a-z0-9_]+", "'fact_' slug / identifier"),
    (r"(?i)\bmaster_guidance\b", "'master_guidance' (strategy-consult machinery)"),
    (r"(?i)\bfact_submit\b", "'fact_submit' (pipeline verb)"),
    (r"(?i)\bverifier\b", "'verifier' (system machinery)"),
    (r"(?i)\bworker\b", "'worker' (swarm machinery)"),
    (r"(?i)\bglobal memory\b", "'global memory' (system store)"),
]


def _model() -> str:
    """Return the explicit Pi summary-writer assignment."""
    value = os.environ.get("DANUS_PI_HUMAN_SUMMARY_MODEL", "").strip()
    if not value:
        raise RuntimeError("DANUS_PI_HUMAN_SUMMARY_MODEL is required")
    return value


def _thinking() -> str:
    """Return the explicit Pi summary-writer thinking level."""
    value = os.environ.get("DANUS_PI_HUMAN_SUMMARY_THINKING", "").strip()
    if not value:
        raise RuntimeError("DANUS_PI_HUMAN_SUMMARY_THINKING is required")
    return value


_effort = _thinking  # compatibility for callers/tests using the legacy name


def _strip_code_fence(text: str) -> str:
    """Strip a single outer wrapping markdown fence (e.g. ```` ```markdown ... ``` ````)."""
    stripped = text.strip("\n")
    m = _FENCE_OPEN_RE.match(stripped)
    if not m:
        return text
    body = stripped[m.end():]
    if body.rstrip().endswith("```"):
        body = body.rstrip()[:-3].rstrip("\n")
        return body + "\n"
    return text


def _extract_pi_output(stdout: str) -> Tuple[Optional[str], Optional[str]]:
    """Decode Pi JSONL stdout when present, validating ``stopReason == 'stop'``.

    If ``stdout`` is plain text (non-JSONL, e.g. from test stubs or legacy
    non-JSON callers), returns ``(stdout, None)`` unchanged.
    """
    lines = [ln for ln in stdout.splitlines() if ln.strip()]
    if not lines:
        return None, "Pi produced empty stdout (no report)"
    # Detect Pi JSONL stream: first non-empty line is a JSON object with a "type" key.
    try:
        first = json.loads(lines[0])
    except json.JSONDecodeError:
        return stdout, None
    if not isinstance(first, dict) or not isinstance(first.get("type"), str):
        return stdout, None

    final_texts: List[str] = []
    for number, line in enumerate(lines, start=1):
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return None, f"Pi JSONL stdout line {number} is not valid JSON"
        if not isinstance(event, dict):
            continue
        etype = event.get("type")
        if etype in ("error", "provider_error"):
            msg = next((event.get(k) for k in ("message", "error", "errorMessage", "detail")
                        if isinstance(event.get(k), str) and event.get(k)), "provider error")
            return None, f"Pi emitted error event: {msg}"
        if etype != "message_end":
            continue
        message = event.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        stop_reason = message.get("stopReason")
        if stop_reason == "toolUse":
            continue
        if stop_reason != "stop":
            err_detail = next((message.get(k) for k in ("errorMessage", "error", "message")
                               if isinstance(message.get(k), str) and message.get(k)), "")
            suffix = f": {err_detail}" if err_detail else ""
            return None, f"Pi report author stopped early with stopReason={stop_reason!r}{suffix}"
        content = message.get("content")
        if not isinstance(content, list):
            return None, "Pi final assistant message has invalid content"
        blocks = [b.get("text") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        if not blocks or any(not isinstance(b, str) for b in blocks):
            return None, "Pi final assistant message has no usable text blocks"
        final_texts.append("\n".join(blocks))

    if not final_texts:
        return None, "Pi JSONL stream contained no completed assistant message"
    return "\n".join(final_texts), None


def _drive(prompt: str, *, thinking: Optional[str] = None, artifact_noun: str = "report") -> Dict[str, Any]:
    """Run the isolated offline Pi driver once and classify the outcome honestly.

    Requests ``json_mode=True`` when ``driver.run_agent`` supports it so
    truncated or aborted runs fail honestly instead of writing partial text.
    """
    kwargs: Dict[str, Any] = {"model": _model(), "thinking": thinking or _thinking()}
    try:
        params = inspect.signature(driver.run_agent).parameters
        if "json_mode" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            kwargs["json_mode"] = True
    except (TypeError, ValueError):
        pass
    try:
        cp: Any = driver.run_agent(prompt, **kwargs)
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        cp = e
    res = classify_outcome(cp, artifact_noun=artifact_noun)
    res["stderr_full"] = str(getattr(cp, "stderr", "") or "")
    res["cmd"] = getattr(cp, "args", None) or getattr(cp, "cmd", None)
    if res["status"] == "ok":
        text, decode_err = _extract_pi_output(res["stdout"])
        if decode_err or not (text and text.strip()):
            res["status"] = "error"
            res["error"] = decode_err or f"Pi produced empty output (no {artifact_noun})"
            res["stdout"] = ""
        else:
            res["stdout"] = text
    return res


def _parse_selector_json(text: str, max_index: int) -> Optional[Tuple[List[int], List[int]]]:
    """Parse ``{"essential_results": [...], "supporting_results": [...]}`` from
    raw, fenced, or prose-wrapped selector output."""
    candidate = _strip_code_fence(text).strip()
    decoder = json.JSONDecoder()
    start = candidate.find("{")
    best: Optional[Tuple[List[int], List[int]]] = None
    while start >= 0:
        try:
            obj, end = decoder.raw_decode(candidate, start)
        except json.JSONDecodeError:
            start = candidate.find("{", start + 1)
            continue
        if isinstance(obj, dict) and ("essential_results" in obj or "supporting_results" in obj):
            def _clean_list(raw_val: Any) -> Optional[List[int]]:
                if raw_val is None:
                    return []
                if not isinstance(raw_val, list):
                    return None
                cleaned: List[int] = []
                for item in raw_val:
                    if isinstance(item, bool):
                        continue
                    if isinstance(item, int) and 1 <= item <= max_index:
                        if item not in cleaned:
                            cleaned.append(item)
                    elif isinstance(item, str):
                        m = re.search(r"\d+", item)
                        if m:
                            n = int(m.group(0))
                            if 1 <= n <= max_index and n not in cleaned:
                                cleaned.append(n)
                return cleaned

            ess = _clean_list(obj.get("essential_results"))
            sup = _clean_list(obj.get("supporting_results"))
            if ess is not None and sup is not None and (ess or sup):
                best = (ess, sup)
        start = candidate.find("{", max(end, start + 1))
    return best


def _run_log_enabled() -> bool:
    return os.environ.get("DANUS_HUMAN_SUMMARY_RUN_LOG", "1").lower() not in ("0", "false", "no")


def _write_run_log(
    project_dir: Path,
    metadata: Dict[str, Any],
    phases: Sequence[Dict[str, Any]],
    envelope: Dict[str, Any],
) -> Optional[str]:
    """Failure-isolated per-call diagnostic log under ``<project>/report/.runs/``."""
    if not _run_log_enabled():
        return None
    try:
        stamp = utc_now().replace(":", "-")
        run_dir = Path(project_dir) / "report" / ".runs" / f"{stamp}-summary_write"
        run_dir.mkdir(parents=True, exist_ok=True)
        log_path = run_dir / "log.md"
        parts = ["## Header", f"- utc: {utc_now()}"]
        for k, v in metadata.items():
            parts.append(f"- {k}: {v}")
        for idx, phase in enumerate(phases, start=1):
            parts.append(f"\n## Phase {idx}: {phase.get('name', 'run')}")
            parts.append(f"- status: {phase.get('status')}")
            parts.append(f"- returncode: {phase.get('returncode')}")
            parts.append(f"- prompt_chars: {phase.get('prompt_chars')}")
            if phase.get("error"):
                parts.append(f"- error: {phase.get('error')}")
            if phase.get("stderr_full"):
                parts.append("\n### stderr\n" + str(phase["stderr_full"])[-4000:])
        parts.append("\n## Returned Envelope\n```json")
        parts.append(json.dumps(envelope, ensure_ascii=False, indent=2, default=str))
        parts.append("```\n")
        log_path.write_text("\n".join(parts), encoding="utf-8")
        return str(log_path)
    except Exception:  # noqa: BLE001 — logging must never break report generation
        return None


def leak_findings(report: str) -> List[str]:
    """Every leak-pattern hit in ``report`` (deduplicated, human-readable). Empty
    list ⇒ the report is clean of ids and machinery vocabulary."""
    return _scan_leaks(report, _LEAK_PATTERNS)


def _operator_language() -> Optional[str]:
    """The operator's narrative language from repo-root ``OPERATOR.md`` (the
    ``**Language:**`` field), or ``None`` if it is still the blank template."""
    path = _REPO_ROOT / "OPERATOR.md"
    if not path.is_file():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        if "**Language:**" in line:
            val = line.split("**Language:**", 1)[1].strip()
            return val if val and not val.startswith("_(") else None
    return None


def _select_two_phase(
    pdir: Path,
    entries: Sequence[Dict[str, Any]],
    *,
    budget: int,
    focus: Optional[str],
    phases_log: List[Dict[str, Any]],
) -> Tuple[List[int], List[int], str]:
    """Run Phase 1 isolated selector over scrubbed statements-only catalog.

    Handles single-batch catalogs directly and slices multi-thousand-fact
    catalogs into budget-sized batches. Falls back deterministically to
    ``assemble.heuristic_select`` if the selector fails or emits invalid JSON.
    """
    max_index = len(entries)
    selector_budget = max(4_000, int(budget * 0.85))
    batches = assemble.slice_catalog_batches(entries, selector_budget)
    all_ess: List[int] = []
    all_sup: List[int] = []
    any_ok = False

    per_batch_ess = max(10, min(35, 35 // max(1, len(batches))))
    per_batch_sup = max(20, min(80, 80 // max(1, len(batches))))
    for b_idx, batch in enumerate(batches, start=1):
        b_info = (b_idx, len(batches)) if len(batches) > 1 else None
        sel_prompt = assemble.build_selector_prompt(
            pdir,
            batch,
            focus=focus,
            batch_info=b_info,
            target_essential=per_batch_ess,
            target_supporting=per_batch_sup,
        )
        sel_res = _drive(sel_prompt, artifact_noun="selection")
        phases_log.append({
            "name": f"selector_batch_{b_idx}" if len(batches) > 1 else "selector",
            "status": sel_res["status"],
            "returncode": sel_res["returncode"],
            "prompt_chars": len(sel_prompt),
            "error": sel_res.get("error"),
            "stderr_full": sel_res.get("stderr_full", ""),
        })
        if sel_res["status"] != "ok":
            continue
        parsed = _parse_selector_json(sel_res["stdout"], max_index)
        if parsed is None:
            continue
        any_ok = True
        ess, sup = parsed
        for i in ess:
            if i not in all_ess:
                all_ess.append(i)
        for i in sup:
            if i not in all_sup and i not in all_ess:
                all_sup.append(i)

    if any_ok and (all_ess or all_sup):
        return all_ess, all_sup, ("selector_batched" if len(batches) > 1 else "selector")

    ess, sup = assemble.heuristic_select(entries, budget)
    return ess, sup, "dag_fallback"


# --------------------------------------------------------------------------- #
# tool                                                                         #
# --------------------------------------------------------------------------- #

def summary_write(
    project: Optional[str] = None,
    language: Optional[str] = None,
    fact_ids: Optional[List[str]] = None,
    focus: Optional[str] = None,
) -> Dict[str, Any]:
    """Write a clean, human-facing progress report for a project to
    ``<project>/report/report.md``.

    Assembles the writer prompt + ``PROBLEM.md`` + scrubbed glossary + a
    **scrubbed, id-free** bundle of verified results (stripping frontmatter AND
    remapping inline 16-hex ``fact_id``s to neutral ``Result N`` labels), drives
    an isolated Pi agent, strips any accidental outer markdown fence, and runs a
    LEAK CHECK backstop.

    Handles large fact graphs cleanly in three tiers:
      - ``single_pass`` when the full scrubbed prompt fits within
        ``DANUS_HUMAN_SUMMARY_CHAR_BUDGET`` (default 400,000 chars);
      - ``curated`` when ``fact_ids`` is supplied (selected facts in full; their
        direct predecessors as statements only);
      - ``two_phase`` when the full bundle exceeds budget (Phase 1 isolated
        selector over statements-only catalog -> Phase 2 bounded writer).

    ``language`` sets the report's narrative language (math terminology stays
    English). If omitted, resolves from ``OPERATOR.md`` ``**Language:**``, else
    defaults to English. ``focus`` optionally passes an editorial focus note.
    """
    pdir = resolve_project(project)
    lang = language or _operator_language() or "English"
    report_path = pdir / "report" / "report.md"
    budget = assemble.char_budget()
    phases_log: List[Dict[str, Any]] = []
    selection_source: Optional[str] = None

    if fact_ids:
        mode = "curated"
        prompt_opt, stats = assemble.build_curated_prompt(
            pdir, fact_ids, language=lang, focus=focus, budget=budget
        )
        if prompt_opt is None:
            out: Dict[str, Any] = {
                "report_md_path": str(report_path),
                "language": lang,
                "mode": mode,
                "status": "bad_fact_ids",
                "returncode": None,
                "leak_findings": [],
                "stderr_tail": "",
                "unknown_fact_ids": stats["unknown_fact_ids"],
                "total_facts": stats["total_facts"],
                "error": f"{len(stats['unknown_fact_ids'])} selected fact id(s) are not in the fact graph",
            }
            out["log_path"] = _write_run_log(pdir, {"project": pdir.name, "mode": mode, "language": lang}, phases_log, out)
            return out
        prompt = prompt_opt
    else:
        single_prompt = assemble.build_prompt(pdir, language=lang, focus=focus)
        _ids, entries, id_to_label = assemble.statements_catalog(pdir)
        if len(single_prompt) <= budget or not entries:
            mode = "single_pass"
            prompt = single_prompt
            stats = {
                "total_facts": len(entries),
                "full_proof_facts": len(entries),
                "statement_only_facts": 0,
                "omitted_facts": 0,
                "prompt_chars": len(prompt),
                "budget_chars": budget,
            }
        else:
            mode = "two_phase"
            ess, sup, selection_source = _select_two_phase(
                pdir, entries, budget=budget, focus=focus, phases_log=phases_log
            )
            prompt, stats = assemble.build_selected_prompt(
                pdir,
                entries,
                ess,
                sup,
                id_to_label=id_to_label,
                language=lang,
                focus=focus,
                budget=budget,
            )

    res = _drive(prompt, artifact_noun="report")
    phases_log.append({
        "name": "writer",
        "status": res["status"],
        "returncode": res["returncode"],
        "prompt_chars": len(prompt),
        "error": res.get("error"),
        "stderr_full": res.get("stderr_full", ""),
    })

    out = {
        "report_md_path": str(report_path),
        "language": lang,
        "mode": mode,
        "status": res["status"],
        "returncode": res["returncode"],
        "leak_findings": [],
        "stderr_tail": res["stderr_tail"],
        "total_facts": stats["total_facts"],
        "full_proof_facts": stats["full_proof_facts"],
        "statement_only_facts": stats["statement_only_facts"],
        "prompt_chars": stats["prompt_chars"],
        "budget_chars": stats["budget_chars"],
    }
    if selection_source is not None:
        out["selection_source"] = selection_source

    if res["status"] != "ok":
        out["error"] = res.get("error")
        out["log_path"] = _write_run_log(
            pdir, {"project": pdir.name, "mode": mode, "language": lang}, phases_log, out
        )
        return out

    report = _strip_code_fence(res["stdout"])
    leaks = leak_findings(report)
    out["leak_findings"] = leaks
    report_path.parent.mkdir(parents=True, exist_ok=True)
    if leaks:
        # DO NOT keep a leaky report under the clean name. Quarantine it for
        # inspection and report an honest non-ok status.
        leaky_path = report_path.with_name("report.leaky.md")
        leaky_path.write_text(report, encoding="utf-8")
        if report_path.exists():
            report_path.unlink()  # never leave a stale clean report next to a leaky run
        out["status"] = "leak"
        out["error"] = "report contains leaked identifiers/machinery; not kept as report.md"
        out["leaky_md_path"] = str(leaky_path)
        out["log_path"] = _write_run_log(
            pdir, {"project": pdir.name, "mode": mode, "language": lang}, phases_log, out
        )
        return out

    report_path.write_text(report, encoding="utf-8")
    out["log_path"] = _write_run_log(
        pdir, {"project": pdir.name, "mode": mode, "language": lang}, phases_log, out
    )
    return out


# --------------------------------------------------------------------------- #
# app                                                                         #
# --------------------------------------------------------------------------- #

_TOOLS = {
    "summary_write": summary_write,
}


def build_app() -> FastMCP:
    """Build the stdio MCP app exposing ``summary_write``."""
    app = FastMCP("human-summary")
    for name, fn in _TOOLS.items():
        app.tool(name=name)(fn)
    return app
