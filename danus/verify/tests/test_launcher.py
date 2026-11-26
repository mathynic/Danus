"""Offline command, JSONL, validation, and failure tests for the Pi verifier."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import HTTPException

from danus.verify import launcher

_STMT = "For every integer n, n + 0 equals n."
_PROOF = "Zero is the additive identity; adding it changes nothing, so n + 0 = n."


@contextmanager
def _env(**kv):
    old = {k: os.environ.get(k) for k in kv}
    try:
        for k, value in kv.items():
            if value is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(value)
        yield
    finally:
        for k, value in old.items():
            if value is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = value


def _write_stub(directory: Path, body: str) -> Path:
    path = directory / "fake_pi.py"
    path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


_VALID_CORRECT = {
    "verification_report": {"summary": "valid", "critical_errors": [], "gaps": []},
    "verdict": "correct",
    "repair_hints": "",
}
_VALID_WRONG = {
    "verification_report": {
        "summary": "invalid",
        "critical_errors": [{"location": "proof", "issue": "unsupported step"}],
        "gaps": [],
    },
    "verdict": "wrong",
    "repair_hints": "Prove the unsupported step.",
}


def _stub_event(payload, *, fenced: bool = False) -> str:
    text = json.dumps(payload)
    if fenced:
        text = f"```json\n{text}\n```"
    event = {"type": "message_end", "message": {
        "role": "assistant", "content": [{"type": "text", "text": text}],
        "stopReason": "stop",
    }}
    return (
        "import json, os, sys\n"
        "assert os.environ['DANUS_ROLE'] == 'verifier'\n"
        "assert os.environ['DANUS_EXECUTION_PROFILE'] == 'verifier_text'\n"
        f"print({json.dumps(json.dumps(event))})\n"
    )


def _event_json(payload, *, stop_reason: str = "stop") -> str:
    return json.dumps({"type": "message_end", "message": {
        "role": "assistant", "content": [{"type": "text", "text": json.dumps(payload)}],
        "stopReason": stop_reason,
    }})


def _stub_text_event(text: str) -> str:
    event = {"type": "message_end", "message": {
        "role": "assistant", "content": [{"type": "text", "text": text}],
        "stopReason": "stop",
    }}
    return f"import json\nprint({json.dumps(json.dumps(event))})\n"


_STUB_FAIL = "import sys\nprint('boom', file=sys.stderr)\nsys.exit(7)\n"
_STUB_CONTEXT_FAIL = (
    "import sys\nprint('maximum context length exceeded', file=sys.stderr)\nsys.exit(1)\n"
)
_STUB_SLOW = "import time\ntime.sleep(10)\n"
_STUB_NO_FINAL = "import json\nprint(json.dumps({'type':'agent_start'}))\n"
_STUB_MALFORMED = "print('startup noise on stdout')\n"


@contextmanager
def _service(stub_body: str, *, timeout: str = "0"):
    with tempfile.TemporaryDirectory() as tmp:
        tmpd = Path(tmp)
        stub = _write_stub(tmpd, stub_body)
        with _env(
            DANUS_PI_BIN=str(stub),
            DANUS_PI_VERIFY_MODEL="local-qwen/test",
            DANUS_PI_VERIFY_THINKING="low",
            VERIFIER_RESULTS_DIR=str(tmpd / "runs"),
            VERIFY_AGENT_HOME=str(tmpd / "home"),
            DANUS_VERIFY_TIMEOUT_SECONDS=timeout,
            CODEX_TIMEOUT_SECONDS=None,
        ):
            (tmpd / "home").mkdir(exist_ok=True)
            yield tmpd


def _run(run_id="RID"):
    return launcher.run_verification(run_id, _STMT, _PROOF)


def test_build_verifier_command_shape():
    with tempfile.TemporaryDirectory() as tmp, _env(
        DANUS_PI_BIN="/abs/pi",
        VERIFY_AGENT_HOME=tmp,
        DANUS_PI_VERIFY_MODEL="local-qwen/test",
        DANUS_PI_VERIFY_THINKING="low",
    ):
        command = launcher.build_verifier_command("RID", _STMT, _PROOF)
    assert command[0] == "/abs/pi"
    assert command[1:11] == [
        "--mode", "json", "--print", "--no-session", "--approve",
        "--no-context-files", "--no-skills", "--no-prompt-templates",
        "--no-themes", "--no-extensions",
    ]
    assert "--append-system-prompt" in command
    assert "--skill" in command
    assert command[command.index("--model") + 1] == "local-qwen/test"
    assert command[command.index("--thinking") + 1] == "low"
    assert command[command.index("--tools") + 1] == "read,search_arxiv_theorems,read_paper_source,web_search"
    assert "write" not in command[command.index("--tools") + 1].split(",")
    assert "bash" not in command[command.index("--tools") + 1].split(",")
    assert "do not write an output file" in command[-1].lower()


def test_build_prompt_includes_external_refs_and_project_when_provided():
    refs = [{"key": "Ben01", "arxiv": "2208.03830", "cited_for": "Theorem 1.1"}]
    prompt = launcher.build_prompt("RID", _STMT, _PROOF, external_refs=refs, project="sigma-3-cube")
    assert "External_refs" in prompt
    assert "2208.03830" in prompt and "Theorem 1.1" in prompt
    assert "Project: sigma-3-cube" in prompt
    assert "runtime/projects/sigma-3-cube/fact_graph/facts/<fact_id>.md" in prompt
    bare = launcher.build_prompt("RID", _STMT, _PROOF)
    assert "External_refs" not in bare and "Project:" not in bare


def test_parser_recovers_nested_verdict_and_rejects_top_vs_nested_conflict():
    nested_wrong = {
        "verification_report": {
            "summary": "Algebraic expansion is false.",
            "critical_errors": [{"location": "Step 1", "issue": "Missing -y^3 term."}],
            "gaps": [],
            "verdict": "wrong",
        },
        "repair_hints": "Fix the expansion.",
    }
    parsed = launcher.parse_pi_verification(_event_json(nested_wrong))
    assert parsed["verdict"] == "wrong"
    assert parsed["repair_hints"] == "Fix the expansion."

    nested_hints = {
        "verification_report": {
            "summary": "Gap in Step 2.",
            "critical_errors": [],
            "gaps": [{"location": "Step 2", "issue": "Missing bound."}],
            "verdict": "wrong",
            "repair_hints": "Add the bound.",
        },
    }
    parsed_hints = launcher.parse_pi_verification(_event_json(nested_hints))
    assert parsed_hints["verdict"] == "wrong" and parsed_hints["repair_hints"] == "Add the bound."

    nested_op_err = {
        "verification_report": {
            "summary": "PDF unreadable.",
            "critical_errors": [],
            "gaps": [],
            "verdict": "error",
        },
    }
    with pytest.raises(launcher.PiVerifierStopped, match="operational failure"):
        launcher.parse_pi_verification(_event_json(nested_op_err))

    conflicting = {
        "verification_report": {
            "summary": "ambiguous",
            "critical_errors": [],
            "gaps": [],
            "verdict": "wrong",
        },
        "verdict": "correct",
        "repair_hints": "",
    }
    with pytest.raises(ValueError, match="conflicting"):
        launcher.parse_pi_verification(_event_json(conflicting))


def test_parser_recovers_unescaped_latex_backslashes_raw_newlines_and_trailing_commas():
    # Simulates a math LLM emitting raw LaTeX escapes (\sigma, \Phi, \neq, \underline),
    # an already-escaped \\frac, a literal newline inside summary, and a trailing comma.
    raw_text = (
        '{\n'
        '  "verification_report": {\n'
        '    "summary": "Since \\sigma_3(p^a) \\neq m^3 and \\Phi_{3a}(p) = \\underline{v}^3\n'
        'using \\\\frac{a}{b}, every step holds.",\n'
        '    "critical_errors": [],\n'
        '    "gaps": [],\n'
        '  },\n'
        '  "verdict": "correct",\n'
        '  "repair_hints": "",\n'
        '}'
    )
    event = {"type": "message_end", "message": {
        "role": "assistant", "content": [{"type": "text", "text": raw_text}],
        "stopReason": "stop",
    }}
    parsed = launcher.parse_pi_verification(json.dumps(event))
    assert parsed["verdict"] == "correct"
    assert r"\sigma_3(p^a)" in parsed["verification_report"]["summary"]
    assert r"\Phi_{3a}(p)" in parsed["verification_report"]["summary"]
    assert r"\underline{v}^3" in parsed["verification_report"]["summary"]
    assert r"\frac{a}{b}" in parsed["verification_report"]["summary"]


def test_run_retries_once_on_malformed_json_and_preserves_attempt_logs():
    # Attempt 1 emits unrecoverable non-JSON text (exit 0); attempt 2 emits valid correct JSON.
    stub_body = (
        "import json, pathlib, sys\n"
        "state = pathlib.Path('attempt_count.txt')\n"
        "n = int(state.read_text()) + 1 if state.exists() else 1\n"
        "state.write_text(str(n))\n"
        "if n == 1:\n"
        "    ev = {'type':'message_end','message':{'role':'assistant','content':[{'type':'text','text':'oops no json'}],'stopReason':'stop'}}\n"
        "else:\n"
        "    assert 'Formatting reminder:' in sys.argv[-1]\n"
        "    ev = {'type':'message_end','message':{'role':'assistant','content':[{'type':'text','text':json.dumps("
        + repr(_VALID_CORRECT)
        + ")}],'stopReason':'stop'}}\n"
        "print(json.dumps(ev))\n"
    )
    with _service(stub_body) as tmpd, _env(DANUS_VERIFY_RETRIES="1"):
        result = _run("RID_RETRY")
        assert result["verdict"] == "correct"
        assert (tmpd / "runs" / "RID_RETRY" / "attempt_1.log.md").exists()
        assert (tmpd / "runs" / "RID_RETRY" / "log.md").exists()
        assert (tmpd / "home" / "attempt_count.txt").read_text() == "2"


def test_run_retries_transient_abort_but_never_retries_wrong_or_operational_error():
    # Transient abort on attempt 1 -> succeeds on attempt 2.
    abort_then_ok = (
        "import json, pathlib\n"
        "state = pathlib.Path('abort_count.txt')\n"
        "n = int(state.read_text()) + 1 if state.exists() else 1\n"
        "state.write_text(str(n))\n"
        "if n == 1:\n"
        "    ev = {'type':'message_end','message':{'role':'assistant','content':[],'stopReason':'aborted'}}\n"
        "else:\n"
        "    ev = {'type':'message_end','message':{'role':'assistant','content':[{'type':'text','text':json.dumps("
        + repr(_VALID_CORRECT)
        + ")}],'stopReason':'stop'}}\n"
        "print(json.dumps(ev))\n"
    )
    with _service(abort_then_ok) as tmpd, _env(DANUS_VERIFY_RETRIES="1"):
        assert _run("RID_ABORT")["verdict"] == "correct"
        assert (tmpd / "home" / "abort_count.txt").read_text() == "2"

    # Explicit mathematical wrong verdict is NEVER retried.
    wrong_counter = (
        "import json, pathlib\n"
        "state = pathlib.Path('wrong_count.txt')\n"
        "n = int(state.read_text()) + 1 if state.exists() else 1\n"
        "state.write_text(str(n))\n"
        "ev = {'type':'message_end','message':{'role':'assistant','content':[{'type':'text','text':json.dumps("
        + repr(_VALID_WRONG)
        + ")}],'stopReason':'stop'}}\n"
        "print(json.dumps(ev))\n"
    )
    with _service(wrong_counter) as tmpd, _env(DANUS_VERIFY_RETRIES="2"):
        assert _run("RID_WRONG")["verdict"] == "wrong"
        assert (tmpd / "home" / "wrong_count.txt").read_text() == "1"

    # Explicit operational verdict="error" is NEVER retried.
    op_err = {
        "verification_report": {"summary": "PDF unreadable", "critical_errors": [], "gaps": []},
        "verdict": "error",
        "repair_hints": "",
    }
    op_counter = (
        "import json, pathlib\n"
        "state = pathlib.Path('op_count.txt')\n"
        "n = int(state.read_text()) + 1 if state.exists() else 1\n"
        "state.write_text(str(n))\n"
        "ev = {'type':'message_end','message':{'role':'assistant','content':[{'type':'text','text':json.dumps("
        + repr(op_err)
        + ")}],'stopReason':'stop'}}\n"
        "print(json.dumps(ev))\n"
    )
    with _service(op_counter) as tmpd, _env(DANUS_VERIFY_RETRIES="2"):
        with pytest.raises(HTTPException) as caught:
            _run("RID_OP")
        assert caught.value.status_code == 502
        assert (tmpd / "home" / "op_count.txt").read_text() == "1"


def test_assignment_is_explicit_and_does_not_inherit_worker():
    with _env(DANUS_PI_VERIFY_MODEL=None, DANUS_PI_VERIFY_THINKING="low",
              DANUS_PI_HIGH_MODEL="local-qwen/worker"):
        with pytest.raises(HTTPException) as caught:
            launcher.build_verifier_command("RID", _STMT, _PROOF)
    assert caught.value.status_code == 500
    assert "DANUS_PI_VERIFY_MODEL" in caught.value.detail


def test_allocate_run_id_retries_on_collision():
    with tempfile.TemporaryDirectory() as tmp, _env(
        VERIFIER_RESULTS_DIR=str(Path(tmp) / "runs")
    ):
        base = launcher.generate_run_id(_STMT)
        launcher._results_root().mkdir(parents=True)
        (launcher._results_root() / base).mkdir()
        original = launcher.generate_run_id
        launcher.generate_run_id = lambda statement: base  # type: ignore[assignment]
        try:
            run_id = launcher._allocate_run_id(_STMT)
        finally:
            launcher.generate_run_id = original  # type: ignore[assignment]
        assert run_id == f"{base}_2"


def test_parse_accepts_raw_and_single_fenced_object():
    for fenced in (False, True):
        stdout = _run_stub_stdout(_stub_event(_VALID_CORRECT, fenced=fenced))
        assert launcher.parse_pi_verification(stdout) == _VALID_CORRECT


def _run_stub_stdout(body: str) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        stub = _write_stub(Path(tmp), body)
        env = os.environ.copy()
        env.update(DANUS_ROLE="verifier", DANUS_EXECUTION_PROFILE="verifier_text")
        import subprocess
        return subprocess.run([str(stub)], env=env, text=True,
                              capture_output=True, check=True).stdout


@pytest.mark.parametrize("payload, message", [
    ({**_VALID_CORRECT, "extra": True}, "top-level"),
    ({**_VALID_CORRECT, "verdict": "maybe"}, "verdict"),
    ({**_VALID_CORRECT, "repair_hints": "unneeded"}, "correct verdict"),
    ({**_VALID_WRONG, "verification_report": {
        "summary": "bad", "critical_errors": [
            {"location": "proof", "issue": "bad", "extra": True}], "gaps": []}},
     "needs non-empty location and issue"),
    ({**_VALID_WRONG, "repair_hints": ""}, "wrong verdict"),
    ({**_VALID_WRONG, "verification_report": {
        "summary": "bad", "critical_errors": [], "gaps": []}}, "wrong verdict"),
])
def test_validator_rejects_inconsistent_payloads(payload, message):
    with pytest.raises(ValueError, match=message):
        launcher.validate_verification_payload(payload)


def test_parser_recovers_prose_and_consistent_duplicates_but_rejects_conflicts():
    prose = {"type": "message_end", "message": {
        "role": "assistant", "content": [{"type": "text",
        "text": 'Here is the result: ' + json.dumps(_VALID_CORRECT)}],
        "stopReason": "stop"}}
    assert launcher.parse_pi_verification(json.dumps(prose)) == _VALID_CORRECT

    duplicate = {"type": "message_end", "message": {
        "role": "assistant", "content": [{"type": "text", "text":
        json.dumps(_VALID_CORRECT) + "\n" + json.dumps(_VALID_CORRECT)}],
        "stopReason": "stop"}}
    assert launcher.parse_pi_verification(json.dumps(duplicate)) == _VALID_CORRECT

    conflicting = {"type": "message_end", "message": {
        "role": "assistant", "content": [{"type": "text", "text":
        json.dumps(_VALID_CORRECT) + "\n" + json.dumps(_VALID_WRONG)}],
        "stopReason": "stop"}}
    with pytest.raises(ValueError, match="conflicting verifier verdict"):
        launcher.parse_pi_verification(json.dumps(conflicting))

    split = {"type": "message_end", "message": {
        "role": "assistant", "content": [
            {"type": "text", "text": "Completed review. "},
            {"type": "text", "text": json.dumps(_VALID_CORRECT)},
        ], "stopReason": "stop"}}
    assert launcher.parse_pi_verification(json.dumps(split)) == _VALID_CORRECT

    with pytest.raises(ValueError, match="stdout line"):
        launcher.parse_pi_verification("diagnostic")


def test_parser_rejects_non_success_stop_even_with_correct_payload():
    with pytest.raises(ValueError, match="stopped with 'error'"):
        launcher.parse_pi_verification(_event_json(_VALID_CORRECT, stop_reason="error"))


def test_parser_treats_operational_failure_as_no_verdict():
    operational = {
        "verification_report": {
            "summary": "web search service unavailable",
            "critical_errors": [],
            "gaps": [],
        },
        "verdict": "error",
        "repair_hints": "",
    }
    with pytest.raises(launcher.PiVerifierStopped, match="operational failure"):
        launcher.parse_pi_verification(_event_json(operational))


def test_run_operational_failure_returns_service_error_not_wrong():
    operational = {
        "verification_report": {
            "summary": "web search service unavailable",
            "critical_errors": [],
            "gaps": [],
        },
        "verdict": "error",
        "repair_hints": "",
    }
    with _service(_stub_event(operational)):
        with pytest.raises(HTTPException) as caught:
            _run()
    assert caught.value.status_code == 502
    assert "operational failure" in caught.value.detail
    assert "wrong" not in caught.value.detail


def test_failure_reason_identifies_context_limit_in_stderr_and_pi_error_event():
    expected = "context or input limit"
    assert expected in launcher._verification_failure_reason(
        "", "provider error: maximum context length exceeded"
    )
    event = {"type": "message_end", "message": {
        "role": "assistant", "content": [], "stopReason": "error",
        "errorMessage": "maximum context length exceeded",
    }}
    stdout = json.dumps(event)
    assert expected in launcher._verification_failure_reason(stdout, "")
    with pytest.raises(ValueError, match="context or input limit"):
        launcher.parse_pi_verification(stdout)


@pytest.mark.parametrize("message, expected", [
    ("No API key provided for provider openai-codex", "authentication"),
    ("billing hard limit reached", "rate limit or quota"),
    ("529 overloaded_error", "upstream server error"),
])
def test_failure_reason_covers_common_provider_diagnostics(message, expected):
    event = {"type": "message_end", "message": {
        "role": "assistant", "content": [], "stopReason": "error",
        "errorMessage": message,
    }}
    assert expected in launcher._verification_failure_reason(json.dumps(event), "")


def test_run_success_and_log_capture():
    with _service(_stub_event(_VALID_CORRECT)) as tmpd:
        assert _run()["verdict"] == "correct"
        log = (tmpd / "runs" / "RID" / "log.md").read_text()
        assert "PI STDOUT (JSONL)" in log and "PI STDERR" in log
        assert "duration_seconds:" in log and "returncode: 0" in log


def test_run_wrong_is_structured():
    with _service(_stub_event(_VALID_WRONG)):
        result = _run()
    assert result["verdict"] == "wrong" and result["repair_hints"]


@pytest.mark.parametrize("body, expected", [
    (_STUB_FAIL, "exit code 7"),
    (_STUB_CONTEXT_FAIL, "context or input limit"),
    (_stub_text_event('{"verdict":"correct"} {"verdict":"wrong"}'),
     "final response was rejected by Danus's JSON contract"),
    (_STUB_NO_FINAL, "exactly one final"),
    (_STUB_MALFORMED, "stdout line"),
    (_stub_event({**_VALID_CORRECT, "verdict": "wrong"}), "wrong verdict"),
])
def test_run_failures_are_500_never_accept(body, expected):
    with _service(body):
        with pytest.raises(HTTPException) as caught:
            _run()
    assert caught.value.status_code == 500 and expected in caught.value.detail
    assert "Verification run RID" in caught.value.detail


def test_run_timeout_is_504():
    with _service(_STUB_SLOW, timeout="1"):
        with pytest.raises(HTTPException) as caught:
            _run()
    assert caught.value.status_code == 504 and "timed out" in caught.value.detail


def test_provider_error_stop_is_not_misreported_as_json_contract_failure():
    body = (
        "import json\n"
        f"print({json.dumps(json.dumps({'type': 'message_end', 'message': {
            'role': 'assistant', 'content': [], 'stopReason': 'error',
            'errorMessage': 'maximum context length exceeded'}}))})\n"
    )
    with _service(body):
        with pytest.raises(HTTPException) as caught:
            _run()
    assert caught.value.status_code == 502
    assert "context or input limit" in caught.value.detail
    assert "JSON contract" not in caught.value.detail


def test_aborted_pi_run_has_a_specific_non_verdict_error():
    body = "import json\n" + f"print({json.dumps(_event_json(_VALID_CORRECT, stop_reason='aborted'))})\n"
    with _service(body):
        with pytest.raises(HTTPException) as caught:
            _run()
    assert caught.value.status_code == 502
    assert "aborted before returning a verdict" in caught.value.detail


def test_invalid_timeout_is_reported_before_pi_starts():
    with _service(_stub_event(_VALID_CORRECT), timeout="not-a-number"):
        with pytest.raises(HTTPException) as caught:
            _run()
    assert caught.value.status_code == 500
    assert "non-negative integer" in caught.value.detail
    assert "no Pi process was started" in caught.value.detail
    assert "Verification run RID" in caught.value.detail


def test_unwritable_results_directory_has_actionable_error():
    with _service(_stub_event(_VALID_CORRECT)) as tmpd:
        runs = tmpd / "runs"
        runs.write_text("not a directory", encoding="utf-8")
        with pytest.raises(HTTPException) as caught:
            _run()
    assert caught.value.status_code == 500
    assert "Could not prepare verifier results directory" in caught.value.detail
    assert "Verification run RID" in caught.value.detail


def test_log_write_failure_does_not_hide_original_timeout(monkeypatch):
    def fail_log(*args, **kwargs):
        raise OSError("disk is full")

    monkeypatch.setattr(launcher, "_write_log", fail_log)
    with _service(_STUB_SLOW, timeout="1"):
        with pytest.raises(HTTPException) as caught:
            _run()
    assert caught.value.status_code == 504
    assert "timed out" in caught.value.detail
    assert "disk is full" in caught.value.detail


def test_log_write_failure_withholds_a_valid_verdict(monkeypatch):
    def fail_log(*args, **kwargs):
        raise OSError("disk is full")

    monkeypatch.setattr(launcher, "_write_log", fail_log)
    with _service(_stub_event(_VALID_CORRECT)):
        with pytest.raises(HTTPException) as caught:
            _run()
    assert caught.value.status_code == 500
    assert "valid correct response" in caught.value.detail
    assert "disk is full" in caught.value.detail
    assert "no verdict reached the fact-submission gate" in caught.value.detail


def test_unexpected_subprocess_error_is_reported_and_logged(monkeypatch):
    def fail_run(*args, **kwargs):
        raise RuntimeError("subprocess wrapper failed")

    monkeypatch.setattr(launcher.subprocess, "run", fail_run)
    with _service(_stub_event(_VALID_CORRECT)) as tmpd:
        with pytest.raises(HTTPException) as caught:
            _run()
        assert caught.value.status_code == 500
        assert "subprocess wrapper failed" in caught.value.detail
        log = (tmpd / "runs" / "RID" / "log.md").read_text(encoding="utf-8")
        assert "RuntimeError: subprocess wrapper failed" in log


def test_missing_pi_is_500():
    with tempfile.TemporaryDirectory() as tmp, _env(
        DANUS_PI_BIN=str(Path(tmp) / "missing-pi"),
        DANUS_PI_VERIFY_MODEL="local-qwen/test",
        DANUS_PI_VERIFY_THINKING="low",
        VERIFIER_RESULTS_DIR=str(Path(tmp) / "runs"),
        VERIFY_AGENT_HOME=str(Path(tmp) / "home"),
    ):
        with pytest.raises(HTTPException) as caught:
            _run()
    assert caught.value.status_code == 500 and "failed to start" in caught.value.detail


def test_ensure_agent_home_provisions_missing_home():
    with tempfile.TemporaryDirectory(prefix="verify_home_") as tmp:
        home = Path(tmp) / "agent"
        with _env(VERIFY_AGENT_HOME=str(home)):
            assert launcher.ensure_agent_home() == home.resolve()
            assert (home / "AGENTS.md").resolve() == (
                launcher._REPO_ROOT / "agents" / "contracts" / "verifier.md").resolve()
            assert (home / ".agents" / "skills").resolve() == (
                launcher._REPO_ROOT / "agents" / "skills" / "verify").resolve()
            launcher.ensure_agent_home()


def test_ensure_agent_home_rejects_wrong_contract_link():
    with tempfile.TemporaryDirectory(prefix="verify_home_") as tmp:
        home = Path(tmp) / "agent"
        home.mkdir()
        wrong = Path(tmp) / "wrong.md"
        wrong.write_text("wrong", encoding="utf-8")
        (home / "AGENTS.md").symlink_to(wrong)
        with _env(VERIFY_AGENT_HOME=str(home)):
            with pytest.raises(RuntimeError, match="wrong target"):
                launcher.ensure_agent_home()


def test_build_prompt_uses_absolute_paths_and_inlines_cited_facts():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        facts_dir = root / "demo" / "fact_graph" / "facts"
        facts_dir.mkdir(parents=True)
        known_fid = "deadbeef12345678"
        missing_fid = "abcdef0123456789"
        (facts_dir / f"{known_fid}.md").write_text(
            "---\nfact_id: deadbeef12345678\n---\n\n## statement\nFor all $n \\ge 1$, $S(n) = n^2$.\n\n## proof\nInduction.\n",
            encoding="utf-8",
        )
        with _env(DANUS_AGENTS_ROOT=str(root)):
            prompt = launcher.build_prompt(
                run_id="R1",
                statement="Main theorem.",
                proof=f"By fact {known_fid} and missing fact {missing_fid}, the claim holds.",
                project="demo",
            )
        assert str(facts_dir.resolve()) in prompt
        assert str((launcher._REPO_ROOT / "danus" / "core" / "glossary_global.json").resolve()) in prompt
        assert "Cited_facts_context" in prompt
        assert "$S(n) = n^2$" in prompt
        assert f"`{missing_fid}`: NOT FOUND" in prompt


def test_pi_auto_recovered_error_then_stop_succeeds():
    # Mirrors real Pi auto-retry runs where an earlier assistant turn stopped with
    # stopReason='error' and a later assistant turn succeeded with stopReason='stop'.
    stream = "\n".join([
        json.dumps({"type": "message_end", "message": {
            "role": "assistant", "content": [], "stopReason": "error",
            "errorMessage": "Stream ended without finish_reason",
        }}),
        json.dumps({"type": "message_end", "message": {
            "role": "assistant", "stopReason": "stop",
            "content": [{"type": "text", "text": json.dumps(_VALID_CORRECT)}],
        }}),
    ]) + "\n"
    parsed = launcher.parse_pi_verification(stream)
    assert parsed["verdict"] == "correct"


def test_latex_backslash_control_chars_preserved_in_json_repair():
    raw_json = (
        '{"verification_report": {"summary": "Gap in \\ref{lem:1}", '
        '"critical_errors": [{"location": "Lemma 1", '
        '"issue": "Need \\frac{a}{b} = \\beta + \\alpha"}], "gaps": []}, '
        '"verdict": "wrong", "repair_hints": "Prove \\frac{a}{b} = \\beta."}'
    )
    stream = json.dumps({"type": "message_end", "message": {
        "role": "assistant", "stopReason": "stop",
        "content": [{"type": "text", "text": raw_json}],
    }}) + "\n"
    parsed = launcher.parse_pi_verification(stream)
    assert parsed["verdict"] == "wrong"
    assert "\\frac{a}{b}" in parsed["repair_hints"]
    assert "\\beta" in parsed["repair_hints"]
    assert "\\ref{lem:1}" in parsed["verification_report"]["summary"]


def test_transient_nonzero_exit_retries_and_succeeds():
    # Attempt 1 exits 1 with transient overload stderr; Attempt 2 succeeds cleanly.
    with tempfile.TemporaryDirectory() as tmp:
        counter = Path(tmp) / "count.txt"
        body = (
            "import json, sys\n"
            "from pathlib import Path\n"
            f"p = Path({str(counter)!r})\n"
            "n = int(p.read_text()) if p.exists() else 0\n"
            "p.write_text(str(n + 1))\n"
            "if n == 0:\n"
            "    sys.stderr.write('Our servers are currently overloaded. Please try again later.\\n')\n"
            "    sys.exit(1)\n"
            f"print({json.dumps(_event_json(_VALID_CORRECT))})\n"
        )
        with _service(body), _env(DANUS_VERIFY_RETRIES="1"):
            out = _run()
        assert out["verdict"] == "correct"
        assert counter.read_text() == "2"


def test_write_log_allows_none_duration():
    with tempfile.TemporaryDirectory() as tmp:
        lp = Path(tmp) / "log.md"
        launcher._write_log(lp, ["pi"], "2026-01-01T00:00:00Z", "out", "err", duration_seconds=None)
        assert "duration_seconds: \n" in lp.read_text(encoding="utf-8")


def main() -> None:
    raise SystemExit("run this module with pytest")


if __name__ == "__main__":
    main()
