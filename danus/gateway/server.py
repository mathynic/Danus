#!/usr/bin/env python3
"""Danus gateway — the role-gated MCP server.

A thin MCP wrapper over ``danus.core`` (the truth stores) + one external
integration (``danus.integrations`` arXiv search). It exposes only the verbs an
LLM can't do reliably itself (content-addressed writes, cascade integrity, the
verifier-gated fact write, BM25) — reads / local memory / novelty judgment are
the agent's own file operations, deliberately NOT tools.

The permission model (which tools each role sees) lives in ``roles.py``. The
``fact_submit`` tool is the ONLY fact-write path: it runs the glossary-coverage
check, calls the verify service, writes the node IFF the verdict is ``correct``,
and ALWAYS traces the verdict to global memory (kind ``verification``) — accept,
reject, or accept-but-write-failed — so a verdict is never stored by nobody (the
verify service is stateless).

Config is read from the environment at CALL time (not import time) so the server
is testable and reconfigurable:
  DANUS_PROJECT_DIR   the project dir a worker is pinned to (fallback for main)
  DANUS_AGENTS_ROOT   root holding all projects (<root>/<project>); lets main
                      address any project by name via the ``project`` arg
  DANUS_AUTHOR        this agent's id, for attribution
  DANUS_ROLE          worker | main | verifier | all  (selects exposed tools;
                      unset falls back to the read-only verifier set — fail-closed)
  DANUS_VERIFY_URL    verify-service endpoint for fact_submit
  DANUS_PROBLEM_ID    problem id stamped on written facts (default: project name)
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from danus._mcp import FastMCP
from danus.core import FactGraph, GlobalMemory
from danus.core.factgraph import serialize_fact
from danus.core.schema import Fact, clean_external_refs, compute_fact_id
from danus.integrations import read_paper as _read_paper
from danus.integrations import search as _arxiv_search

from .hybrid_retrieval import hybrid_fact_search, hybrid_is_enabled, log_retrieval_event
from .roles import tools_for

_PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_VERIFY_RUN_ID_RE = re.compile(r"\b(\d{8}T\d{6}Z_[0-9a-f]{12}(?:_\d+)?)\b", re.IGNORECASE)
# Global-memory channels reserved for main-agent strategy or verifier tracing.
_WORKER_FORBIDDEN_GM_KINDS = frozenset({"master_guidance", "elaboration", "verification"})


# --------------------------------------------------------------------------- #
# config resolution (env read at call time — testable / reconfigurable)       #
# --------------------------------------------------------------------------- #

def _author() -> str:
    return os.environ.get("DANUS_AUTHOR", "unknown")


def _role() -> str:
    # Fail-closed: an UNSET role gets the most-restrictive read-only set, same as
    # a mis-typed one (roles.tools_for). Dev use of the full set is explicit:
    # DANUS_ROLE=all.
    return os.environ.get("DANUS_ROLE", "verifier")


def _project(project: Optional[str] = None) -> Path:
    """Resolve the project dir to operate on.

    Workers (``DANUS_ROLE=worker``) are strictly pinned to ``DANUS_PROJECT_DIR``
    even when ``DANUS_AGENTS_ROOT`` is inherited in the environment: passing a
    different ``project`` name is rejected rather than crossing project
    boundaries.

    For non-worker roles (``main``/``all``), ``project`` selects
    ``<DANUS_AGENTS_ROOT>/<project>`` (validated to a single path segment).
    """
    agents_root = os.environ.get("DANUS_AGENTS_ROOT", "")
    project_dir = os.environ.get("DANUS_PROJECT_DIR", "")
    if _role() == "worker":
        if not project_dir:
            raise RuntimeError("DANUS_PROJECT_DIR is not set for worker role")
        pinned = Path(project_dir)
        if project and project != pinned.name:
            raise RuntimeError(
                f"worker role is pinned to project {pinned.name!r}; cannot target {project!r}"
            )
        return pinned
    if project:
        if not agents_root:
            raise RuntimeError("DANUS_AGENTS_ROOT is not set; cannot resolve a project by name")
        if not _PROJECT_NAME_RE.match(project):
            raise RuntimeError(f"invalid project name: {project!r}")
        pdir = Path(agents_root) / project
        if not pdir.is_dir():
            raise RuntimeError(f"no such project: {project!r} (under {agents_root})")
        return pdir
    if not project_dir:
        raise RuntimeError("DANUS_PROJECT_DIR is not set and no project was given")
    return Path(project_dir)


def _gm(project: Optional[str] = None) -> GlobalMemory:
    return GlobalMemory(_project(project))


def _fg(project: Optional[str] = None) -> FactGraph:
    return FactGraph(_project(project))


class VerifyServiceHTTPError(RuntimeError):
    """An HTTP error returned by the verifier, including its response detail."""

    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"verify service returned HTTP {status_code}: {detail}")


class VerifyServiceResponseError(RuntimeError):
    """The verifier replied, but its response did not follow the JSON contract."""


class FactSubmissionSetupError(RuntimeError):
    """The gateway could not resolve the project before calling the verifier."""


def _verify_http_error_detail(exc: urllib.error.HTTPError) -> str:
    """Extract FastAPI's useful ``detail`` without exposing an unbounded body."""
    try:
        body = exc.read(8192).decode("utf-8", errors="replace").strip()
    finally:
        exc.close()
    detail = ""
    if body:
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            detail = body
        else:
            if isinstance(payload, dict):
                value = payload.get("detail")
                if isinstance(value, str):
                    detail = value
                elif value is not None:
                    detail = json.dumps(value, ensure_ascii=False)
            if not detail:
                detail = body
    detail = " ".join(detail.split())
    if detail.casefold() in {"internal server error", "server error"}:
        detail = ""
    return detail[:500] or "the service returned no diagnostic detail"


def _verification_run_id(detail: str) -> Optional[str]:
    match = _VERIFY_RUN_ID_RE.search(detail)
    return match.group(1) if match else None


def _verify(
    statement: str,
    proof: str,
    external_refs: Optional[List[Dict[str, Any]]] = None,
    project: Optional[str] = None,
) -> Dict[str, Any]:
    """POST {statement, proof[, external_refs, project]} to the verify service; return its JSON."""
    verify_url = os.environ.get("DANUS_VERIFY_URL", "")
    if not verify_url:
        raise RuntimeError("DANUS_VERIFY_URL is not set (verify service not wired yet)")
    try:
        timeout = int(os.environ.get("DANUS_VERIFY_TIMEOUT", "3600"))
    except ValueError:
        timeout = 3600
    body_obj: Dict[str, Any] = {"statement": statement, "proof": proof}
    if external_refs:
        body_obj["external_refs"] = external_refs
    if project:
        body_obj["project"] = project
    data = json.dumps(body_obj).encode("utf-8")
    req = urllib.request.Request(
        verify_url, data=data, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (trusted local URL)
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = _verify_http_error_detail(exc)
        raise VerifyServiceHTTPError(exc.code, detail) from exc
    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise VerifyServiceResponseError("verifier returned invalid JSON") from exc


def _verification_error_result(
    error: Exception,
    undefined_symbols: List[str],
) -> Dict[str, Any]:
    """Return an explicit non-verdict result so workers do not treat outages as rejects."""
    status_code = error.status_code if isinstance(error, VerifyServiceHTTPError) else None
    if isinstance(error, VerifyServiceHTTPError):
        detail = error.detail
        category = "verifier_service_error"
    elif isinstance(error, VerifyServiceResponseError):
        detail = str(error)
        category = "verifier_response_error"
    elif isinstance(error, FactSubmissionSetupError):
        detail = str(error)
        category = "fact_submission_setup_error"
    else:
        detail = str(error)
        category = "verifier_transport_error"
    detail = " ".join(detail.split())[:500] or type(error).__name__
    if "was rejected by danus's json contract" in detail.casefold():
        category = "verifier_output_error"
    run_id = _verification_run_id(detail)
    service_failure = status_code is None or status_code >= 500 or status_code in {
        401, 403, 404, 408, 425, 429,
    }
    if status_code is not None and not service_failure:
        category = "verifier_request_rejected"
    status_label = f" with HTTP {status_code}" if status_code is not None else ""

    result: Dict[str, Any] = {
        # ``accepted`` is deliberately tri-state.  False is reserved for a
        # completed mathematical rejection; None means the verifier never
        # supplied a mathematical verdict.  This prevents clients (especially
        # LLM workers) from collapsing an outage or formatting failure into
        # "the proof was wrong" merely by testing a falsey value.
        "accepted": None,
        "verdict": "error",
        "mathematical_verdict": None,
        "submission_status": "not_evaluated",
        "proof_rejected": False,
        "error_category": category,
        "error": (
            f"{'Fact submission setup failed' if isinstance(error, FactSubmissionSetupError) else 'Verifier request failed'}"
            f"{status_label}: {detail}. "
            "No verdict reached the fact-submission gate and this fact was not written."
        ),
        "no_verdict": True,
        "undefined_symbols": undefined_symbols,
    }
    if service_failure:
        if isinstance(error, FactSubmissionSetupError):
            result["next_action"] = (
                "No verifier request ran. Do not rewrite the statement or proof; report this project/configuration "
                "error to the main agent before retrying."
            )
        elif category == "verifier_output_error":
            result["next_action"] = (
                "This is a verifier output-format failure, not a proof rejection. Do not rewrite the "
                "statement or proof. Report the error and verification run ID to the main agent; the main "
                "agent can inspect the verifier log and decide whether to retry the unchanged submission."
            )
        else:
            result["next_action"] = (
                "Do not rewrite the statement or proof based on this service error. Stop and report the error "
                "to the main agent; retry the unchanged submission only after the verifier issue is diagnosed."
            )
    else:
        result["next_action"] = (
            "Use the verifier's specific response detail to correct the request. This response is not a "
            "mathematical proof verdict."
        )
    if status_code is not None:
        result["http_status"] = status_code
    if run_id is not None:
        result["verification_run_id"] = run_id
    return result


def _validate_verify_response(result: Dict[str, Any]) -> Optional[str]:
    """Fail closed if a 200 response does not satisfy the verifier API contract.

    The verify service validates Pi's final output, but this second boundary
    protects the fact graph from stale, misrouted, or otherwise malformed HTTP
    responses.
    """
    if set(result) != {"verification_report", "verdict", "repair_hints"}:
        return "verifier response has missing or unexpected top-level fields"
    report = result.get("verification_report")
    if not isinstance(report, dict) or set(report) != {"summary", "critical_errors", "gaps"}:
        return "verification_report has missing or unexpected fields"
    if not isinstance(report.get("summary"), str) or not report["summary"].strip():
        return "verification_report.summary must be a non-empty string"
    for field in ("critical_errors", "gaps"):
        findings = report.get(field)
        if not isinstance(findings, list):
            return f"verification_report.{field} must be a list"
        for index, finding in enumerate(findings):
            if (not isinstance(finding, dict)
                    or set(finding) != {"location", "issue"}
                    or not isinstance(finding.get("location"), str)
                    or not finding["location"].strip()
                    or not isinstance(finding.get("issue"), str)
                    or not finding["issue"].strip()):
                return (f"verification_report.{field}[{index}] needs non-empty "
                        "location and issue")
    verdict = result.get("verdict")
    if verdict not in ("correct", "wrong"):
        return "verdict must be correct or wrong"
    hints = result.get("repair_hints")
    if not isinstance(hints, str):
        return "repair_hints must be a string"
    has_findings = bool(report["critical_errors"] or report["gaps"])
    if verdict == "correct" and (has_findings or hints != ""):
        return "correct verdict requires no errors, no gaps, and empty repair_hints"
    if verdict == "wrong" and (not has_findings or not hints.strip()):
        return "wrong verdict requires an error or gap and non-empty repair_hints"
    return None


# --------------------------------------------------------------------------- #
# global memory                                                               #
# --------------------------------------------------------------------------- #

def gm_add(
    kind: str,
    claim: str,
    evidence: str = "",
    verifiable: Optional[bool] = None,
    glossary: Optional[Dict[str, str]] = None,
    links: Optional[Dict[str, Any]] = None,
    project: Optional[str] = None,
) -> Dict[str, Any]:
    """Publish a finding to shared global memory (claim + evidence). Verifiable
    kinds (conclusion/example/counterexample/proof_attempt) require explicit
    evidence; judgments (plan/direction/obstacle/dead_end/master_guidance/elaboration)
    do not. Define your symbols in ``glossary`` and reuse project terminology.

    Main agent: pass ``project`` to target one of several projects by name;
    workers omit it (pinned to their own project) and cannot publish reserved
    channels (``master_guidance``, ``elaboration``, ``verification``)."""
    if _role() == "worker" and kind in _WORKER_FORBIDDEN_GM_KINDS:
        raise ValueError(
            f"worker role cannot publish global_memory kind {kind!r}; "
            "reserved for main-agent strategy or verifier tracing"
        )
    entry_id = _gm(project).append(
        kind, claim=claim, evidence=evidence, author=_author(),
        verifiable=verifiable, glossary=glossary, links=links,
    )
    return {"id": entry_id, "kind": kind}


def gm_search(query: str, kinds: Optional[List[str]] = None, limit_per_kind: int = 10,
              project: Optional[str] = None) -> Dict[str, Any]:
    """BM25 over shared global-memory findings. Use to reuse others' results,
    avoid duplicate work, and learn which paths already died. Main agent: pass
    ``project`` to search a specific project; workers omit it."""
    return _gm(project).search(query, kinds=kinds, limit_per_kind=limit_per_kind)


# --------------------------------------------------------------------------- #
# fact graph                                                                  #
# --------------------------------------------------------------------------- #

def fact_submit(
    statement: str,
    proof: str,
    predecessors: Optional[List[str]] = None,
    glossary_introduces: Optional[Dict[str, str]] = None,
    intuition: str = "",
    source_id: Optional[str] = None,
    external_refs: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """The only way to write a fact. Runs the glossary-coverage check, calls the
    verifier, and writes the node IFF accepted. ``accepted`` is tri-state:
    ``True`` means a ``correct`` verdict, ``False`` means a mathematical
    ``wrong`` verdict, and ``None`` means no mathematical verdict was obtained.
    Only ``verdict: "wrong"`` is a proof rejection and returns repair hints.
    Cite the returned ``fact_id`` in downstream proofs.

    Once a verdict exists, the verification outcome is recorded to global memory
    (kind ``verification``) when storage is available; a trace failure is returned
    explicitly without hiding the verdict or an already-written fact. ``source_id`` optionally links to the
    global-memory finding being promoted. A verifier service failure returns
    ``verdict: "error"`` with explicit next steps; it is not a mathematical
    rejection and writes no fact.

    When your proof cites an external (published) result, pass it in
    ``external_refs`` as a structured entry — e.g.
    ``{"key": "HL26", "authors": ["Han", "Liu"], "title": "...",
    "arxiv": "2603.03817", "year": 2026, "cited_for": "Theorem 1.2"}`` (ground it
    with ``search_arxiv_theorems``). This is captured on the fact so the paper
    pipeline can cite it without re-deriving; it is mutable metadata and does not
    affect the ``fact_id``."""
    try:
        project_root = _project()
        fg = FactGraph(project_root)
        gm = GlobalMemory(project_root)
        problem_id = os.environ.get("DANUS_PROBLEM_ID", project_root.name)
    except Exception as e:
        detail = " ".join(str(e).split())[:300] or type(e).__name__
        return _verification_error_result(FactSubmissionSetupError(detail), [])

    # glossary coverage is advisory — never let a heuristic bug block submission
    try:
        undefined = fg.undefined_symbols(
            statement=statement, proof=proof, intuition=intuition,
            predecessors=predecessors, glossary_introduces=glossary_introduces,
        )
    except Exception:
        undefined = []

    # 1) Verify. A service/transport error has no mathematical verdict and must
    #    not be presented as a proof rejection or prompt the worker to rewrite.
    cleaned_refs = clean_external_refs(external_refs)
    project_name = project_root.name if _PROJECT_NAME_RE.match(project_root.name) else None
    try:
        import inspect

        params = inspect.signature(_verify).parameters
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        verify_kwargs: Dict[str, Any] = {}
        if cleaned_refs and ("external_refs" in params or has_varkw):
            verify_kwargs["external_refs"] = cleaned_refs
        if project_name and ("project" in params or has_varkw):
            verify_kwargs["project"] = project_name
        result = _verify(statement, proof, **verify_kwargs)
    except Exception as e:
        return _verification_error_result(e, undefined)
    # A successful call that returned a non-dict body (e.g. a bare list) would make
    # the .get() below throw uncaught; treat it as a response error with no verdict
    # rather than leaking a stack trace to the worker.
    if not isinstance(result, dict):
        return _verification_error_result(
            VerifyServiceResponseError(
                f"verifier returned a non-dict body ({type(result).__name__})"
            ),
            undefined,
        )
    response_error = _validate_verify_response(result)
    if response_error:
        return _verification_error_result(
            VerifyServiceResponseError(response_error), undefined
        )
    verdict = result.get("verdict")
    accepted = verdict == "correct"

    # 2) Write the fact iff accepted. Catch write failures (e.g. a revoked
    #    predecessor) so they do NOT skip the trace below.
    fact_id = None
    write_error = None
    fact_write_status = "not_written"
    author = _author()
    if accepted:
        try:
            fact_id = fg.add(
                problem_id=problem_id, author=author, statement=statement, proof=proof,
                predecessors=predecessors, glossary_introduces=glossary_introduces,
                intuition=intuition, external_refs=external_refs,
            )
            fact_write_status = "committed"
        except Exception as e:
            write_error = str(e)
            # FactGraph.add writes the content-addressed fact before merging the
            # glossary. If that second write fails, the fact file may already
            # exist even though add() raised before returning its id. Confirm the
            # complete serialized file before reporting it as committed; an
            # interrupted disk write can leave a truncated file at the same path.
            try:
                normalized_predecessors = [p for p in (predecessors or []) if p]
                normalized_glossary = glossary_introduces or {}
                candidate_id = compute_fact_id(
                    problem_id=problem_id,
                    predecessors=normalized_predecessors,
                    glossary_introduces=normalized_glossary,
                    statement=statement,
                    proof=proof,
                )
                if fg.exists(candidate_id):
                    fact_write_status = "partial_or_unknown"
                    expected = serialize_fact(Fact(
                        fact_id=candidate_id,
                        problem_id=problem_id,
                        author=author,
                        predecessors=normalized_predecessors,
                        statement=statement,
                        proof=proof,
                        glossary_introduces=normalized_glossary,
                        intuition=intuition,
                        external_refs=clean_external_refs(external_refs),
                    ))
                    if fg.get_raw(candidate_id) == expected:
                        fact_id = candidate_id
                        fact_write_status = "committed"
            except Exception:
                pass

    # 3) Attempt to record the verification outcome to global memory once a verdict exists.
    trace_id = None
    trace_error = None
    try:
        trace_id = gm.append(
            "verification",
            claim=statement,
            evidence="verdict: correct" if accepted else (result["repair_hints"] or "verdict: wrong"),
            author=author,
            verifiable=False,
            links={"source_id": source_id, "predecessors": predecessors or []},
            verdict=verdict,
            fact_id=fact_id,
            write_error=write_error,
            verification_report=result["verification_report"],
        )
    except Exception as e:
        trace_error = " ".join(str(e).split())[:300] or type(e).__name__

    event_log_error = None
    try:
        if hybrid_is_enabled(project_root):
            event_log_error = log_retrieval_event(
                project_root, "dependency_submission", author=author,
                fact_id=fact_id, accepted=accepted, verdict=verdict,
                predecessor_fact_ids=predecessors or [], source_id=source_id,
            )
    except Exception as e:
        event_log_error = " ".join(str(e).split())[:300] or type(e).__name__

    # 4) Return.
    if not accepted:
        response = {
            "accepted": False,
            "verdict": verdict,
            "mathematical_verdict": "wrong",
            "submission_status": "mathematically_rejected",
            "proof_rejected": True,
            "fact_written": False,
            "fact_write_status": "not_written",
            "repair_hints": result.get("repair_hints"),
            "verification_report": result.get("verification_report"),
            "undefined_symbols": undefined,
        }
        if trace_error:
            response["verification_trace_error"] = trace_error
            response["next_action"] = (
                "The proof was rejected by the verifier. Use repair_hints to revise it; "
                "the verification trace could not be saved, so report that storage error to the main agent."
            )
        return _with_submission_diagnostics(response, trace_id, trace_error, event_log_error)
    if write_error:
        response = {
            "accepted": True, "verdict": "correct", "fact_id": fact_id,
            "mathematical_verdict": "correct",
            "submission_status": (
                "verified_and_written" if fact_write_status == "committed"
                else "verified_not_written"
            ),
            "proof_rejected": False,
            "fact_written": fact_write_status == "committed",
            "fact_write_status": fact_write_status, "write_error": write_error,
            "undefined_symbols": undefined,
            "next_action": (
                "The verifier accepted this proof, but fact persistence reported an error. Do not rewrite "
                "the proof; report the write_error to the main agent and check the fact graph before retrying."
            ),
        }
        return _with_submission_diagnostics(response, trace_id, trace_error, event_log_error)
    response = {"accepted": True, "verdict": "correct", "fact_id": fact_id,
                "mathematical_verdict": "correct",
                "submission_status": "verified_and_written", "proof_rejected": False,
                "fact_written": True, "fact_write_status": "committed",
                "undefined_symbols": undefined}
    return _with_submission_diagnostics(response, trace_id, trace_error, event_log_error)


def _with_submission_diagnostics(
    response: Dict[str, Any], trace_id: Optional[str], trace_error: Optional[str],
    event_log_error: Optional[str],
) -> Dict[str, Any]:
    if trace_id:
        response["verification_trace_id"] = trace_id
    if trace_error:
        response["verification_trace_error"] = trace_error
        response.setdefault(
            "next_action",
            "The verifier outcome is unchanged; do not rewrite the proof because trace storage failed. "
            "Report verification_trace_error to the main agent.",
        )
    if event_log_error:
        response["retrieval_event_error"] = event_log_error
    return response


def fact_search(query: str, limit: int = 10, project: Optional[str] = None,
                cursor: Optional[str] = None) -> Dict[str, Any]:
    """BM25 search over the verified fact graph (statement + proof + glossary),
    the derived fact index rebuilt on demand from the fact files — the fact graph
    stays the single source of truth. Use it **before proving** to check whether a
    fact like yours already exists, and to find the verified facts that bear on
    your subgoal so you can cite their ``fact_id``. Returns ranked ``{fact_id,
    score, statement}``. Main agent: pass ``project`` to search a specific
    project's graph; workers omit it. Hybrid ranking and ``cursor`` pagination
    are available only when that project's ``.danus-recall.json`` explicitly
    enables them. Without it, the legacy BM25 response is unchanged. In an
    enabled project, use ``fact_open`` with a returned ``search_id`` to read the
    full proof and record that the result was opened. If the response includes
    ``next_cursor`` and more recall may help, call ``fact_search`` again with
    the same query and ``cursor=next_cursor`` to retrieve the next page."""
    root = _project(project)
    return hybrid_fact_search(FactGraph(root), query, root, limit=limit,
                              cursor=cursor, author=_author())


def fact_open(fact_id: str, search_id: Optional[str] = None,
              project: Optional[str] = None) -> Dict[str, Any]:
    """Read an active fact and record an opt-in retrieval-open event.

    Use this when opening a fact surfaced by hybrid ``fact_search``. It returns
    the exact stored markdown (including proof), never a generated summary.
    """
    if not re.fullmatch(r"[0-9a-fA-F]{16}", fact_id):
        return {"fact_id": fact_id, "validity": "invalid_id", "fact": None}
    fact_id = fact_id.lower()
    root = _project(project)
    fg = FactGraph(root)
    raw = fg.get_raw(fact_id)
    if raw is None:
        return {"fact_id": fact_id, "validity": "missing_or_revoked", "fact": None}
    if hybrid_is_enabled(root):
        log_retrieval_event(root, "fact_open", author=_author(), fact_id=fact_id,
                            search_id=search_id)
    return {"fact_id": fact_id, "validity": "active", "fact": raw}


def fact_revoke(fact_id: str, reason: str, project: Optional[str] = None) -> Dict[str, Any]:
    """Cascade-revoke a wrong fact and everything that depends on it. Destructive;
    operator / main-agent only. Main agent: pass ``project`` to target the project
    that owns the fact."""
    revoked = _fg(project).revoke(fact_id, reason=reason)
    return {"revoked": revoked}


# --------------------------------------------------------------------------- #
# arXiv theorem search (external integration)                                 #
# --------------------------------------------------------------------------- #

def search_arxiv_theorems(query: str, num_results: int = 10) -> Dict[str, Any]:
    """Semantic search over arXiv theorem statements (Matlas). Returns
    **verbatim, as-published** theorem / lemma / definition statements — statement
    fidelity matters for math reasoning and citation checking. Phrase the query as
    a *complete mathematical statement* when possible. Returns ``status``
    (``ok`` | ``no_match`` | ``unavailable`` | ``rate_limited`` | ``error``) and
    ranked results, each with ``title``, the full ``theorem`` text, ``arxiv_id``,
    and the in-paper ``theorem_id``. ``unavailable`` / ``rate_limited`` / ``error``
    is an operational failure, not proof that a theorem does not exist. When
    ``arxiv_id`` or a primary source URL is known — or when you need surrounding
    definitions from a paper — call ``read_paper_source``."""
    return _arxiv_search(query, num_results=num_results)


def read_paper_source(
    arxiv_id: Optional[str] = None,
    url: Optional[str] = None,
    local_path: Optional[str] = None,
    query: Optional[str] = None,
    offset: int = 0,
    max_chars: int = 12000,
) -> Dict[str, Any]:
    """Read bounded primary-source text from an arXiv paper, remote PDF/HTML URL,
    or workspace-local paper file (``.pdf`` / ``.tex`` / ``.txt`` / ``.md`` /
    ``.html``). Supply exactly one of ``arxiv_id``, ``url``, or ``local_path``.

    For arXiv papers (by ``arxiv_id`` or arXiv URL), automatically prefers
    verbatim LaTeX source (``e-print``), then arXiv HTML, then PDF extraction so
    math notation and surrounding definitions stay intact. Pass ``query`` (e.g.
    ``"Theorem 1.1"``) to jump straight to matching verbatim excerpts with
    surrounding context, or paginate with ``offset`` and ``max_chars``.

    Returns ``untrusted: true`` and ``status`` in ``ok`` | ``not_found`` |
    ``unavailable`` | ``rate_limited`` | ``unreadable_pdf`` |
    ``unsupported_format`` | ``error``, plus ``transcription_quality`` for PDFs.
    ``unavailable`` / ``rate_limited`` / ``unreadable_pdf`` are operational or
    transcription limitations, never mathematical proof that a citation is wrong."""
    return _read_paper(
        arxiv_id=arxiv_id,
        url=url,
        local_path=local_path,
        query=query,
        offset=offset,
        max_chars=max_chars,
    )


# --------------------------------------------------------------------------- #
# role-based registration                                                     #
# --------------------------------------------------------------------------- #

_TOOLS = {
    "gm_add": gm_add,
    "gm_search": gm_search,
    "fact_submit": fact_submit,
    "fact_search": fact_search,
    "fact_open": fact_open,
    "fact_revoke": fact_revoke,
    "search_arxiv_theorems": search_arxiv_theorems,
    "read_paper_source": read_paper_source,
}


def build_app(role: Optional[str] = None) -> FastMCP:
    """Build the stdio MCP app exposing exactly the tools ``role`` may use.
    ``role`` defaults to ``DANUS_ROLE`` (env); unset falls back to the read-only
    verifier set (fail-closed)."""
    app = FastMCP("danus-core")
    for name in tools_for(role if role is not None else _role()):
        app.tool(name=name)(_TOOLS[name])
    return app
