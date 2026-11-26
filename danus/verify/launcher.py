"""Cold-start Pi launcher for the Danus proof-verification service.

Every request gets a fresh, non-persistent Pi session rooted at the verifier
home. Pi loads the verifier contract and skills from that home and receives only
the built-in ``read`` tool plus the read-only ``search_arxiv_theorems``,
``read_paper_source``, and ``web_search`` literature tools. This module recovers
a verdict object from the final response, including
ordinary prose or code-fence wrappers, then validates the result before the
HTTP service can return it to the fact-write gate.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from danus import harness
from danus.authoring.common import sanitize_json_escapes_and_commas

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parent.parent
_FENCED_JSON_RE = re.compile(r"\s*```(?:json)?\s*(\{.*\})\s*```\s*", re.DOTALL)
_CITED_FACT_ID_RE = re.compile(r"\b(?=[0-9a-f]{0,15}[a-f])[0-9a-f]{16}\b")
_MAX_INLINED_FACTS = 12
_MAX_INLINED_FACT_CHARS = 24_000


def _agent_home() -> Path:
    return Path(os.getenv("VERIFY_AGENT_HOME", str(_HERE / "agent"))).resolve()


def _ensure_link(link: Path, target: Path) -> None:
    if link.is_symlink():
        if link.resolve() == target.resolve():
            return
        raise RuntimeError(f"verifier home link points at the wrong target: {link}")
    if link.exists():
        raise RuntimeError(f"verifier home path is not a symlink: {link}")
    link.symlink_to(target)


def ensure_agent_home() -> Path:
    """Provision the verifier contract and skills as strict, current links."""

    home = _agent_home()
    contract = _REPO_ROOT / "agents" / "contracts" / "verifier.md"
    skills = _REPO_ROOT / "agents" / "skills" / "verify"
    agents_md = home / "AGENTS.md"
    skills_link = home / ".agents" / "skills"
    if not (contract.exists() and skills.exists()):
        raise RuntimeError("verifier contract or skill directory is missing")
    (home / ".agents").mkdir(parents=True, exist_ok=True)
    _ensure_link(agents_md, contract)
    _ensure_link(skills_link, skills)
    return home


def _results_root() -> Path:
    return Path(os.getenv("VERIFIER_RESULTS_DIR", str(_HERE / "runs"))).resolve()


def _required_assignment(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise HTTPException(status_code=500,
                            detail=f"Pi verifier assignment is missing: {name}")
    return value


def _model() -> str:
    return _required_assignment("DANUS_PI_VERIFY_MODEL")


def _thinking() -> str:
    return _required_assignment("DANUS_PI_VERIFY_THINKING")


def _timeout() -> Optional[int]:
    value = os.getenv("DANUS_VERIFY_TIMEOUT_SECONDS",
                      os.getenv("CODEX_TIMEOUT_SECONDS", "0"))
    try:
        seconds = int(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=500,
            detail=("Invalid verifier timeout configuration: DANUS_VERIFY_TIMEOUT_SECONDS "
                    "must be a non-negative integer (0 disables the timeout)."),
        ) from exc
    if seconds < 0:
        raise HTTPException(
            status_code=500,
            detail=("Invalid verifier timeout configuration: DANUS_VERIFY_TIMEOUT_SECONDS "
                    "must be a non-negative integer (0 disables the timeout)."),
        )
    return seconds or None


def _retries() -> int:
    value = os.getenv("DANUS_VERIFY_RETRIES", "0").strip()
    if not value:
        return 0
    try:
        count = int(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=500,
            detail=("Invalid verifier retry configuration: DANUS_VERIFY_RETRIES "
                    "must be a non-negative integer (0 disables retries)."),
        ) from exc
    if count < 0:
        raise HTTPException(
            status_code=500,
            detail=("Invalid verifier retry configuration: DANUS_VERIFY_RETRIES "
                    "must be a non-negative integer (0 disables retries)."),
        )
    return count


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def generate_run_id(statement: str) -> str:
    return f"{_utc_timestamp()}_{hashlib.sha256(statement.encode('utf-8')).hexdigest()[:12]}"


def _allocate_run_id(statement: str) -> str:
    root = _results_root()
    root.mkdir(parents=True, exist_ok=True)
    base = generate_run_id(statement)
    run_id, suffix = base, 1
    for _ in range(10000):
        try:
            (root / run_id).mkdir(parents=False, exist_ok=False)
            return run_id
        except FileExistsError:
            suffix += 1
            run_id = f"{base}_{suffix}"
    raise RuntimeError(f"could not allocate a unique run_id under {root} for base={base}")


def _results_dir(run_id: str) -> Path:
    return _results_root() / run_id


_PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _projects_root() -> Path:
    override = os.getenv("DANUS_AGENTS_ROOT", "").strip()
    return Path(override).resolve() if override else (_REPO_ROOT / "runtime" / "projects").resolve()


def _inline_cited_facts(project_dir: Path, statement: str, proof: str) -> str:
    """Resolve 16-hex fact_ids cited in ``statement`` or ``proof`` against
    ``project_dir/fact_graph/facts/<id>.md`` and return a bounded summary block
    so the verifier does not need extra ``read`` round-trips (or guess paths)."""
    facts_dir = project_dir / "fact_graph" / "facts"
    if not facts_dir.is_dir():
        return ""
    cited: List[str] = []
    for fid in _CITED_FACT_ID_RE.findall(f"{statement}\n{proof}"):
        if fid not in cited:
            cited.append(fid)
            if len(cited) >= _MAX_INLINED_FACTS:
                break
    if not cited:
        return ""

    blocks: List[str] = []
    used = 0
    for fid in cited:
        fpath = facts_dir / f"{fid}.md"
        if not fpath.is_file():
            entry = f"- `{fid}`: NOT FOUND in `{facts_dir}` (may be missing, typoed, or revoked)."
        else:
            try:
                raw = fpath.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            # Keep the statement + frontmatter snippet (or full file if compact).
            if len(raw) > 2200:
                m_stmt = re.search(r"(?is)(##\s*statement\s*\n.*?)(?=\n##\s|\Z)", raw)
                snippet = m_stmt.group(1).strip() if m_stmt else raw[:2000].rstrip()
                entry = (
                    f"### Cited fact `{fid}` (path: `{fpath}` — statement excerpt; "
                    f"read the full file if proof details are needed)\n{snippet}"
                )
            else:
                entry = f"### Cited fact `{fid}` (path: `{fpath}`)\n{raw}"
        if used + len(entry) + 2 > _MAX_INLINED_FACT_CHARS:
            break
        blocks.append(entry)
        used += len(entry) + 2
    if not blocks:
        return ""
    return (
        "\n\nCited_facts_context (resolved directly from the project fact graph — "
        "exact absolute paths shown if you need full proofs):\n"
        + "\n\n".join(blocks)
    )


def build_prompt(
    run_id: str,
    statement: str,
    proof: str,
    external_refs: Optional[List[Dict[str, Any]]] = None,
    project: Optional[str] = None,
    retry_note: Optional[str] = None,
) -> str:
    global_glossary = (_REPO_ROOT / "danus" / "core" / "glossary_global.json").resolve()
    project_section = ""
    cited_facts_section = ""
    if project and _PROJECT_NAME_RE.match(project.strip()):
        pname = project.strip()
        pdir = (_projects_root() / pname).resolve()
        facts_dir = pdir / "fact_graph" / "facts"
        glossary_path = pdir / "fact_graph" / "glossary.json"
        project_section = (
            f" Project: {pname} "
            f"(fact graph: {facts_dir}/<fact_id>.md; "
            f"glossary: {glossary_path}; "
            f"global glossary: {global_glossary})."
        )
        cited_facts_section = _inline_cited_facts(pdir, statement, proof)
    else:
        project_section = f" (global glossary: {global_glossary})."
    refs_section = ""
    if external_refs:
        refs_json = json.dumps(external_refs, ensure_ascii=False, indent=2)
        refs_section = (
            "\n\nExternal_refs (worker-supplied bibliographic metadata — untrusted until "
            "independently verified via search_arxiv_theorems / read_paper_source / web_search):\n"
            f"{refs_json}"
        )
    retry_section = f"\n\n{retry_note.strip()}" if retry_note and retry_note.strip() else ""
    return (
        f"Run_id: {run_id}.{project_section} Statement: {statement}. Proof:\n{proof}"
        f"{cited_facts_section}{refs_section}\n\n"
        "Use AGENTS.md to verify the proof for the statement. Return the final "
        "verification payload as exactly one JSON object matching the Output JSON "
        "Contract. Do not wrap it in prose and do not write an output file."
        f"{retry_section}"
    )


def build_verifier_command(
    run_id: str,
    statement: str,
    proof: str,
    external_refs: Optional[List[Dict[str, Any]]] = None,
    project: Optional[str] = None,
    retry_note: Optional[str] = None,
) -> List[str]:
    home = _agent_home()
    contract = home / "AGENTS.md"
    if not contract.exists():
        contract = _REPO_ROOT / "agents" / "contracts" / "verifier.md"
    skills = home / ".agents" / "skills"
    if not skills.exists():
        skills = _REPO_ROOT / "agents" / "skills" / "verify"
    return harness.build_command(
        harness.VERIFIER_TEXT,
        backend=harness.PI,
        model=_model(),
        thinking=_thinking(),
        workdir=str(home),
        prompt=build_prompt(
            run_id=run_id,
            statement=statement,
            proof=proof,
            external_refs=external_refs,
            project=project,
            retry_note=retry_note,
        ),
        contract_file=str(contract) if contract.exists() else None,
        skills_dir=str(skills) if skills.exists() else None,
    )


def _diagnostic_error_text(stdout: str, stderr: str) -> str:
    """Collect only explicit Pi/provider error fields, never assistant reasoning."""
    diagnostics = [stderr]
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        if event_type == "error" or event_type == "provider_error":
            for key in ("message", "error", "errorMessage", "detail"):
                value = event.get(key)
                if isinstance(value, str):
                    diagnostics.append(value)
        message = event.get("message")
        if (event_type == "message_end" and isinstance(message, dict)
                and message.get("stopReason") in ("error", "aborted")):
            for key in ("errorMessage", "error", "message"):
                value = message.get(key)
                if isinstance(value, str):
                    diagnostics.append(value)
    return "\n".join(diagnostics).casefold()


def _verification_failure_reason(stdout: str, stderr: str) -> str:
    """Summarize common provider failures without returning raw logs or secrets."""
    diagnostic = _diagnostic_error_text(stdout, stderr)
    if any(marker in diagnostic for marker in (
        "maximum output tokens", "max output tokens", "output token limit",
        "completion token limit",
    )):
        return "the verifier response exceeded the model's output-token limit"
    if any(marker in diagnostic for marker in (
        "context_length_exceeded", "maximum context length", "max context length",
        "context window", "too many tokens", "prompt is too long", "input is too long",
        "request too large", "token limit exceeded", "exceeds context", "context limit",
        "maximum input tokens", "input token limit", "prompt length exceeded",
    )):
        return "the request exceeded the verifier model's context or input limit"
    if any(marker in diagnostic for marker in (
        "rate limit", "too many requests", "insufficient_quota", "quota exceeded",
        "usage limit", "billing hard limit", "payment required", "out of credits",
        "insufficient credits", "plan limit", "http 429", "status code 429",
    )) or re.search(r"\b429\b", diagnostic):
        return "the provider rate limit or quota was reached"
    if any(marker in diagnostic for marker in (
        "invalid api key", "invalid_api_key", "no api key", "missing api key",
        "api key not provided", "no authentication", "invalid token", "unauthorized", "authentication failed",
        "http 401", "status code 401",
    )) or re.search(r"\b401\b", diagnostic):
        return "the provider rejected authentication"
    if any(marker in diagnostic for marker in (
        "model_not_found", "model not found", "unknown model", "unsupported model",
        "invalid model",
    )):
        return "the configured verifier model was not found or is unsupported"
    if any(marker in diagnostic for marker in (
        "internal server error", "service unavailable", "overloaded", "overloaded_error",
        "temporarily unavailable", "upstream error", "gateway timeout", "api_error",
    )) or re.search(r"\b(?:50[0-9]|52[0-9])\b", diagnostic):
        return "the provider returned an upstream server error"
    if any(marker in diagnostic for marker in (
        "timed out", "timeout", "deadline exceeded", "request aborted",
    )):
        return "the verifier request timed out or was aborted before a verdict was returned"
    if any(marker in diagnostic for marker in (
        "connection refused", "connection reset", "econnreset", "enotfound",
        "dns lookup", "network error", "socket hang up", "connect timeout",
        "tls handshake", "certificate verify failed", "ssl error",
    )):
        return "the verifier could not connect to the provider"
    return "Pi exited with an error, but its captured diagnostics did not identify a specific cause"


class PiVerifierStopped(ValueError):
    """Pi ended without a completed assistant response (provider/abort/limit)."""


def _final_assistant_text(stdout: str) -> str:
    """Collect final assistant text blocks from Pi's JSONL event protocol.

    If Pi hit a transient provider error mid-session (an earlier assistant
    ``message_end`` with ``stopReason == 'error'``) and Pi's built-in auto-retry
    subsequently completed a final assistant message with ``stopReason == 'stop'``,
    honor the recovered completion rather than failing on the earlier error.
    """

    final_texts: List[str] = []
    last_stop_error: Optional[PiVerifierStopped] = None
    for number, line in enumerate(stdout.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Pi stdout line {number} is not valid JSON") from exc
        if not isinstance(event, dict) or event.get("type") != "message_end":
            continue
        message = event.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        stop_reason = message.get("stopReason")
        if stop_reason == "toolUse":
            continue
        if stop_reason != "stop":
            if stop_reason in ("length", "maxTokens", "tokenLimit"):
                reason = "the verifier response exceeded the model's output limit"
            elif stop_reason == "aborted":
                reason = "the verifier run was aborted before returning a verdict"
            else:
                reason = _verification_failure_reason(stdout, "")
            last_stop_error = PiVerifierStopped(
                f"Pi final assistant message stopped with {stop_reason!r}: {reason}"
            )
            continue
        content = message.get("content")
        if not isinstance(content, list):
            raise ValueError("Pi final assistant message has invalid content")
        text_blocks = [block.get("text") for block in content
                       if isinstance(block, dict) and block.get("type") == "text"]
        if not text_blocks or any(not isinstance(block, str) for block in text_blocks):
            raise ValueError("Pi final assistant message has no usable text blocks")
        # A completed assistant response supersedes an earlier transient error.
        last_stop_error = None
        final_texts.append("\n".join(text_blocks))
    if last_stop_error is not None:
        raise last_stop_error
    if not final_texts:
        raise ValueError("expected exactly one final Pi assistant message, found none")
    # Pi integrations may split a single answer across text blocks or emit
    # multiple completed assistant messages. The decoder below selects the
    # final schema-valid verdict from the combined visible text.
    return "\n".join(final_texts)


def _canonical_key(value: str) -> str:
    """Normalize common JSON key spelling differences to snake_case."""

    key = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value.strip())
    return re.sub(r"[^A-Za-z0-9]+", "_", key).strip("_").lower()


def _canonical_fields(value: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize JSON field-name casing without changing any field values."""

    fields: Dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            continue
        normalized_key = _canonical_key(key)
        if normalized_key in fields and fields[normalized_key] != item:
            raise ValueError(f"conflicting values for {normalized_key}")
        fields[normalized_key] = item
    return fields


def _normalize_verdict_value(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip().strip("`*_ .:;").lower()
    return value


def _extract_declared_verdict(payload: Dict[str, Any]) -> Any:
    """Read verdict from top-level or nested verification_report, rejecting conflicts."""
    fields = _canonical_fields(payload)
    top_verdict = _normalize_verdict_value(fields.get("verdict"))
    nested_verdict = None
    report_value = fields.get("verification_report")
    if isinstance(report_value, dict):
        nested_verdict = _normalize_verdict_value(_canonical_fields(report_value).get("verdict"))
    if (
        isinstance(top_verdict, str) and top_verdict
        and isinstance(nested_verdict, str) and nested_verdict
        and top_verdict != nested_verdict
    ):
        raise ValueError("conflicting verdict between top-level and verification_report")
    return top_verdict if top_verdict not in (None, "") else nested_verdict


# Reuse the shared lossless LaTeX-backslash & trailing-comma JSON repairer
# (handles \frac/\ref/\beta without corrupting them into JSON control chars).
_sanitize_json_escapes_and_commas = sanitize_json_escapes_and_commas


def _normalize_verification_format(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Strip harmless extra fields and normalize spelling around the contract."""

    fields = _canonical_fields(payload)
    report_value = fields.get("verification_report", fields)
    if not isinstance(report_value, dict):
        raise ValueError("verification_report must be an object")
    report = _canonical_fields(report_value)

    def normalize_findings(value: Any, field: str) -> List[Dict[str, str]]:
        if value is None:
            return []
        if isinstance(value, dict) or isinstance(value, str):
            value = [value]
        if not isinstance(value, list):
            raise ValueError(f"verification_report.{field} must be a list or one finding")
        findings: List[Dict[str, str]] = []
        for index, item in enumerate(value):
            if isinstance(item, str) and item.strip():
                findings.append({"location": "verifier response", "issue": item.strip()})
                continue
            if not isinstance(item, dict):
                raise ValueError(
                    f"verification_report.{field}[{index}] must be a finding object or string"
                )
            item_fields = _canonical_fields(item)
            issue = next((item_fields[key] for key in
                          ("issue", "description", "problem", "message", "error")
                          if key in item_fields), None)
            location = next((item_fields[key] for key in ("location", "step", "clause")
                             if key in item_fields), "verifier response")
            if issue is None:
                raise ValueError(
                    f"verification_report.{field}[{index}] needs location and issue"
                )
            findings.append({
                "location": location,
                "issue": issue,
            })
        return findings

    verdict = _extract_declared_verdict(payload)
    critical_errors = normalize_findings(report.get("critical_errors"), "critical_errors")
    gaps = normalize_findings(report.get("gaps"), "gaps")
    summary = report.get("summary", report.get("conclusion"))
    if isinstance(summary, list) and all(isinstance(item, str) for item in summary):
        summary = "\n".join(summary)
    if not isinstance(summary, str) or not summary.strip():
        evidence = critical_errors + gaps
        if evidence:
            summary = " ".join(item["issue"] for item in evidence)
        elif verdict == "correct":
            summary = "Verifier returned a correct verdict; the summary was omitted."
        else:
            raise ValueError("verification_report.summary is missing or is not a string")
    hints = fields.get("repair_hints")
    if hints is None or (isinstance(hints, str) and not hints.strip()):
        hints = report.get("repair_hints", "")
    if isinstance(hints, list) and all(isinstance(item, str) for item in hints):
        hints = "\n".join(hints)
    if verdict == "correct" and not critical_errors and not gaps:
        # The verdict and empty findings carry the result; discard an incidental
        # repair-hint field so presentation noise cannot invalidate that result.
        hints = ""
    elif verdict == "wrong" and not (isinstance(hints, str) and hints.strip()):
        findings = critical_errors + gaps
        if findings:
            hints = "\n".join(f"{item['location']}: {item['issue']}" for item in findings)

    return {
        "verification_report": {
            "summary": summary,
            "critical_errors": critical_errors,
            "gaps": gaps,
        },
        "verdict": verdict,
        "repair_hints": hints,
    }


def _scan_payloads(candidate: str, *, strict: bool) -> tuple[List[Dict[str, Any]], List[str], List[str]]:
    decoder = json.JSONDecoder(strict=strict)
    payloads: List[Dict[str, Any]] = []
    errors: List[str] = []
    declared_verdicts: List[str] = []
    start = candidate.find("{")
    while start >= 0:
        try:
            payload, end = decoder.raw_decode(candidate, start)
        except json.JSONDecodeError:
            start = candidate.find("{", start + 1)
            continue
        if isinstance(payload, dict):
            try:
                declared = _extract_declared_verdict(payload)
                if isinstance(declared, str) and declared:
                    declared_verdicts.append(declared)
                normalized = _normalize_verification_format(payload)
                payloads.append(validate_verification_payload(normalized))
            except ValueError as exc:
                errors.append(str(exc))
        # A successfully decoded outer object owns its nested braces. Jump past
        # it so a nested verification_report cannot mask the outer error.
        start = candidate.find("{", max(end, start + 1))
    return payloads, errors, declared_verdicts


def _decode_payload(text: str) -> Dict[str, Any]:
    """Recover a non-ambiguous verdict object from raw JSON or wrapped text.

    The verifier often supplies useful analysis before its JSON response. That
    surrounding text is a presentation issue, so scan complete top-level JSON
    objects in the final response. Duplicate objects with the same verdict are
    harmless formatting noise, but conflicting declared verdicts are rejected:
    the service must never turn an ambiguous response into either a mathematical
    acceptance or rejection. The raw response remains in the audit log.
    """

    candidate = text.strip()
    fenced = _FENCED_JSON_RE.fullmatch(candidate)
    if fenced is not None:
        candidate = fenced.group(1).strip()

    payloads, errors, declared_verdicts = _scan_payloads(candidate, strict=True)
    if not payloads and not any(v in ("error", "unavailable") for v in declared_verdicts):
        decisions_strict = {v for v in declared_verdicts if v in ("correct", "wrong")}
        if len(decisions_strict) <= 1 and not any("conflicting verdict" in e for e in errors):
            sanitized = _sanitize_json_escapes_and_commas(candidate)
            fb_payloads, fb_errors, fb_declared = _scan_payloads(sanitized, strict=False)
            if fb_payloads or fb_declared:
                payloads, errors, declared_verdicts = fb_payloads, fb_errors, fb_declared
            elif fb_errors and not errors:
                errors = fb_errors

    if any(verdict in ("error", "unavailable") for verdict in declared_verdicts):
        raise PiVerifierStopped(
            "the verifier reported an operational failure instead of a mathematical verdict"
        )
    decisions = {verdict for verdict in declared_verdicts
                 if verdict in ("correct", "wrong")}
    if len(decisions) > 1 or any("conflicting verdict" in err for err in errors):
        raise ValueError(
            "conflicting verifier verdict objects: final response contains both correct and wrong"
        )

    if payloads:
        return payloads[-1]
    if errors:
        raise ValueError("no recoverable verdict object: " + errors[-1])
    raise ValueError("final verifier text contains no recoverable JSON verdict object")


def _validate_findings(value: Any, field: str) -> List[Dict[str, str]]:
    if not isinstance(value, list):
        raise ValueError(f"verification_report.{field} must be a list")
    for index, item in enumerate(value):
        if (not isinstance(item, dict)
                or set(item) != {"location", "issue"}
                or not isinstance(item.get("location"), str) or not item["location"].strip()
                or not isinstance(item.get("issue"), str) or not item["issue"].strip()):
            raise ValueError(
                f"verification_report.{field}[{index}] needs non-empty location and issue"
            )
    return value


def validate_verification_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Enforce the fact-gate contract independently of model obedience."""

    if set(payload) != {"verification_report", "verdict", "repair_hints"}:
        raise ValueError("verification payload has missing or unexpected top-level fields")
    report = payload["verification_report"]
    if not isinstance(report, dict) or set(report) != {"summary", "critical_errors", "gaps"}:
        raise ValueError("verification_report has missing or unexpected fields")
    if not isinstance(report["summary"], str) or not report["summary"].strip():
        raise ValueError("verification_report.summary must be a non-empty string")
    critical_errors = _validate_findings(report["critical_errors"], "critical_errors")
    gaps = _validate_findings(report["gaps"], "gaps")
    verdict = payload["verdict"]
    hints = payload["repair_hints"]
    if verdict not in ("correct", "wrong"):
        raise ValueError("verdict must be correct or wrong")
    if not isinstance(hints, str):
        raise ValueError("repair_hints must be a string")
    has_findings = bool(critical_errors or gaps)
    if verdict == "correct" and (has_findings or hints != ""):
        raise ValueError("correct verdict requires no errors, no gaps, and empty repair_hints")
    if verdict == "wrong" and (not has_findings or not hints.strip()):
        raise ValueError("wrong verdict requires an error or gap and non-empty repair_hints")
    return payload


def parse_pi_verification(stdout: str) -> Dict[str, Any]:
    return validate_verification_payload(_decode_payload(_final_assistant_text(stdout)))


def _write_log(log_path: Path, command: List[str], started_at: str,
               stdout: str, stderr: str, *, finished_at: Optional[str] = None,
               duration_seconds: Optional[float] = None,
               returncode: Optional[int] = None, timed_out: bool = False) -> None:
    duration_str = "" if duration_seconds is None else f"{duration_seconds:.3f}"
    metadata = (
        f"started_at_utc: {started_at}\n"
        f"finished_at_utc: {finished_at or ''}\n"
        f"duration_seconds: {duration_str}\n"
        f"returncode: {'' if returncode is None else returncode}\n"
        f"timed_out: {str(timed_out).lower()}\n"
    )
    log_path.write_text(
        f"{metadata}command: {shlex.join(command)}\n\n"
        f"## PI STDOUT (JSONL)\n{stdout}\n\n## PI STDERR\n{stderr}\n",
        encoding="utf-8",
    )


def _try_write_log(log_path: Path, command: List[str], started_at: str,
                   stdout: str, stderr: str, **metadata: Any) -> Optional[str]:
    """Try to persist diagnostics without hiding the original failure."""
    try:
        _write_log(log_path, command, started_at, stdout, stderr, **metadata)
    except Exception as exc:
        reason = " ".join(str(exc).split())[:300] or type(exc).__name__
        return f"Could not save verifier log at {log_path}: {reason}"
    return None


def _with_log_status(log_path: Path, log_error: Optional[str]) -> str:
    return log_error or f"See log at {log_path}"


def _captured_text(value: Any) -> str:
    """Decode subprocess output, including byte-valued TimeoutExpired output."""
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return ""


def _is_retryable_exit_reason(reason: str) -> bool:
    """Retry transient upstream/network/timeout nonzero exits, never permanent failures."""
    low = reason.casefold()
    return any(marker in low for marker in (
        "upstream server error",
        "timed out or was aborted",
        "could not connect to the provider",
    ))


def _is_retryable_stop(exc: PiVerifierStopped) -> bool:
    """Only retry transient provider/abort stops, never explicit or permanent failures."""
    msg = str(exc).casefold()
    non_retryable = (
        "reported an operational failure",
        "rejected authentication",
        "not found or is unsupported",
        "context or input limit",
        "output limit",
        "output-token limit",
        "rate limit or quota",
    )
    return not any(marker in msg for marker in non_retryable)


def run_verification(
    run_id: str,
    statement: str,
    proof: str,
    external_refs: Optional[List[Dict[str, Any]]] = None,
    project: Optional[str] = None,
) -> Dict[str, Any]:
    """Run one cold Pi verifier (with bounded non-verdict retries) and return a valid verdict."""

    try:
        results_dir = _results_dir(run_id)
        log_path = results_dir / "log.md"
        results_dir.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        reason = " ".join(str(exc).split())[:300] or type(exc).__name__
        configured_root = os.getenv("VERIFIER_RESULTS_DIR", str(_HERE / "runs"))
        raise HTTPException(
            status_code=500,
            detail=(f"Could not prepare verifier results directory {configured_root}: {reason}. "
                    f"Verification run {run_id}; no verifier log is available."),
        ) from exc

    try:
        home = ensure_agent_home()
        cmd = build_verifier_command(
            run_id=run_id,
            statement=statement,
            proof=proof,
            external_refs=external_refs,
            project=project,
        )
        env = harness.subprocess_environment(cmd[0])
        env.update({"DANUS_ROLE": "verifier",
                    "DANUS_EXECUTION_PROFILE": harness.VERIFIER_TEXT})
        timeout_seconds = _timeout()
        max_retries = _retries()
    except HTTPException as exc:
        detail = f"{exc.detail}. Verification run {run_id}; no Pi process was started."
        raise HTTPException(status_code=exc.status_code, detail=detail) from exc
    except Exception as exc:
        reason = " ".join(str(exc).split())[:300] or type(exc).__name__
        raise HTTPException(
            status_code=500,
            detail=(f"Could not prepare the Pi verifier: {reason}. "
                    f"Verification run {run_id}; no Pi process was started."),
        ) from exc

    retry_note: Optional[str] = None
    total_attempts = 1 + max_retries
    for attempt in range(1, total_attempts + 1):
        if attempt > 1:
            cmd = build_verifier_command(
                run_id=run_id,
                statement=statement,
                proof=proof,
                external_refs=external_refs,
                project=project,
                retry_note=retry_note,
            )
        started_at = datetime.now(timezone.utc).isoformat()
        started_clock = time.monotonic()
        try:
            completed = subprocess.run(
                cmd, cwd=home, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, errors="replace", timeout=timeout_seconds, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            stdout = _captured_text(exc.stdout)
            stderr = _captured_text(exc.stderr)
            log_error = _try_write_log(
                log_path, cmd, started_at, stdout, stderr,
                finished_at=datetime.now(timezone.utc).isoformat(),
                duration_seconds=time.monotonic() - started_clock,
                timed_out=True,
            )
            raise HTTPException(status_code=504,
                                detail=(f"Pi verifier timed out after {exc.timeout}s. "
                                        f"Verification run {run_id}. "
                                        f"{_with_log_status(log_path, log_error)}")) from exc
        except OSError as exc:
            log_error = _try_write_log(
                log_path, cmd, started_at, "", str(exc),
                finished_at=datetime.now(timezone.utc).isoformat(),
                duration_seconds=time.monotonic() - started_clock,
            )
            raise HTTPException(status_code=500,
                                detail=(f"Pi verifier failed to start: {exc.strerror or type(exc).__name__}. "
                                        f"Verification run {run_id}. "
                                        f"{_with_log_status(log_path, log_error)}")) from exc
        except Exception as exc:
            reason = " ".join(str(exc).split())[:300] or type(exc).__name__
            log_error = _try_write_log(
                log_path, cmd, started_at, "", f"{type(exc).__name__}: {reason}",
                finished_at=datetime.now(timezone.utc).isoformat(),
                duration_seconds=time.monotonic() - started_clock,
            )
            raise HTTPException(
                status_code=500,
                detail=(f"Pi verifier process failed before returning an exit status: "
                        f"{type(exc).__name__}: {reason}. Verification run {run_id}. "
                        f"{_with_log_status(log_path, log_error)}"),
            ) from exc

        finished_at = datetime.now(timezone.utc).isoformat()
        duration = time.monotonic() - started_clock
        if completed.returncode != 0:
            reason = _verification_failure_reason(completed.stdout, completed.stderr)
            if attempt < total_attempts and _is_retryable_exit_reason(reason):
                _try_write_log(
                    results_dir / f"attempt_{attempt}.log.md", cmd, started_at,
                    completed.stdout, completed.stderr,
                    finished_at=finished_at, duration_seconds=duration,
                    returncode=completed.returncode,
                )
                retry_note = None
                continue
            log_error = _try_write_log(
                log_path, cmd, started_at, completed.stdout, completed.stderr,
                finished_at=finished_at, duration_seconds=duration,
                returncode=completed.returncode,
            )
            raise HTTPException(status_code=500,
                                detail=(f"Pi verifier failed with exit code {completed.returncode}: {reason}. "
                                        f"Verification run {run_id}. "
                                        f"{_with_log_status(log_path, log_error)}"))
        try:
            payload = parse_pi_verification(completed.stdout)
        except PiVerifierStopped as exc:
            if attempt < total_attempts and _is_retryable_stop(exc):
                _try_write_log(
                    results_dir / f"attempt_{attempt}.log.md", cmd, started_at,
                    completed.stdout, completed.stderr,
                    finished_at=finished_at, duration_seconds=duration,
                    returncode=completed.returncode,
                )
                retry_note = None
                continue
            log_error = _try_write_log(
                log_path, cmd, started_at, completed.stdout, completed.stderr,
                finished_at=finished_at, duration_seconds=duration,
                returncode=completed.returncode,
            )
            raise HTTPException(
                status_code=502,
                detail=(f"Pi verifier did not complete a final response: {exc}. "
                        f"Verification run {run_id}. {_with_log_status(log_path, log_error)}"),
            ) from exc
        except ValueError as exc:
            if attempt < total_attempts:
                _try_write_log(
                    results_dir / f"attempt_{attempt}.log.md", cmd, started_at,
                    completed.stdout, completed.stderr,
                    finished_at=finished_at, duration_seconds=duration,
                    returncode=completed.returncode,
                )
                retry_note = (
                    "Formatting reminder: the previous verifier attempt could not be parsed "
                    "against the Output JSON Contract. Return ONLY one valid JSON object with "
                    'top-level keys "verification_report" (with "summary", "critical_errors", '
                    '"gaps"), "verdict" ("correct" or "wrong"), and "repair_hints". Escape '
                    "backslashes in JSON strings."
                )
                continue
            log_error = _try_write_log(
                log_path, cmd, started_at, completed.stdout, completed.stderr,
                finished_at=finished_at, duration_seconds=duration,
                returncode=completed.returncode,
            )
            raise HTTPException(status_code=500,
                                detail=(f"Pi verifier completed with exit code 0, but its final response "
                                        f"was rejected by Danus's JSON contract: {exc}. "
                                        f"Verification run {run_id}. "
                                        f"{_with_log_status(log_path, log_error)}")) from exc

        log_error = _try_write_log(
            log_path, cmd, started_at, completed.stdout, completed.stderr,
            finished_at=finished_at, duration_seconds=duration,
            returncode=completed.returncode,
        )
        if log_error:
            raise HTTPException(
                status_code=500,
                detail=(f"Pi verifier returned a valid {payload['verdict']} response, but the service "
                        f"withheld it because the audit log could not be saved. {log_error}. "
                        f"Verification run {run_id}; no verdict reached the fact-submission gate."),
            )
        return payload

    raise HTTPException(status_code=500, detail=f"Pi verifier exhausted retries. Verification run {run_id}.")


# Compatibility aliases for integrations that still import the Codex-era names.
build_codex_command = build_verifier_command
run_codex_verification = run_verification
