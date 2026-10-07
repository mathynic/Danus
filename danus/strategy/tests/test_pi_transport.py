"""Offline tests for the Pi-login consult transport, including web search.

``subprocess.run`` is stubbed, so no Pi binary, login, or network is needed.
"""

from __future__ import annotations

import json
import subprocess
import types

import pytest

from danus import harness
from danus.strategy import transport as T


def _ev(**kw):
    return json.dumps(kw)


def _msg_end(stop, text="", **extra):
    content = [{"type": "text", "text": text}] if text else []
    return _ev(type="message_end", message={
        "role": "assistant", "stopReason": stop, "content": content,
        "usage": {"input": 10, "output": 5, "reasoning": 2}, **extra})


WEB_TURN = "\n".join([
    _msg_end("toolUse"),
    _ev(type="tool_execution_start", toolCallId="c1", toolName="web_search", args={"query": "q"}),
    _ev(type="tool_execution_end", toolCallId="c1", toolName="web_search"),
    _msg_end("stop", "final guidance"),
])


# ---- command builder ------------------------------------------------------------

def test_sealed_command_has_no_tools_or_extensions():
    cmd = harness.pi_consult_command("pi", "p/m", "high", "SYS")
    assert "--no-tools" in cmd and "--no-extensions" in cmd and "--no-skills" in cmd
    assert "--extension" not in cmd and "--tools" not in cmd


def test_web_command_adds_only_web_search(monkeypatch):
    monkeypatch.delenv("DANUS_WEB_SEARCH_BACKEND", raising=False)
    cmd = harness.pi_consult_command("pi", "p/m", "high", "SYS", web=True, web_extension="/x/web.ts")
    assert "--no-tools" not in cmd
    assert cmd[cmd.index("--tools") + 1] == "web_search"
    assert cmd.count("--extension") == 1 and cmd[cmd.index("--extension") + 1] == "/x/web.ts"
    for flag in ("--no-extensions", "--no-skills", "--no-context-files", "--no-session"):
        assert flag in cmd


def test_web_command_fails_closed_on_bad_backend(monkeypatch):
    monkeypatch.setenv("DANUS_WEB_SEARCH_BACKEND", "off")
    with pytest.raises(RuntimeError):
        harness.pi_consult_command("pi", "p/m", "high", "SYS", web=True)


# ---- event parsing --------------------------------------------------------------

def test_web_tool_turn_is_not_an_error():
    final, err, calls = T._pi_final_message(WEB_TURN, frozenset({"web_search"}))
    assert err is None and calls == ["web_search"]
    assert T._pi_text(final) == "final guidance"


def test_tool_call_rejected_when_sealed():
    _, err, _ = T._pi_final_message(WEB_TURN, frozenset())
    assert err


def test_other_tool_rejected_even_with_web():
    out = WEB_TURN.replace('"web_search", "args"', '"bash", "args"')
    _, err, calls = T._pi_final_message(out, frozenset({"web_search"}))
    assert err and calls == []


def test_ending_on_tool_use_is_failure():
    _, err, _ = T._pi_final_message(_msg_end("toolUse"), frozenset({"web_search"}))
    assert err


def test_error_stop_is_failure():
    _, err, _ = T._pi_final_message(_msg_end("error", "partial"), frozenset({"web_search"}))
    assert err


# ---- consult() ------------------------------------------------------------------

def _run_consult(monkeypatch, stdout, tools):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["env"] = cmd, kw["env"]
        return types.SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(T.harness, "resolve_binary", lambda b: "pi")
    monkeypatch.setattr(T.harness, "pi_web_extension_path", lambda: "/x/web.ts")
    res = T.PiLoginTransport("p/m").consult(
        "prompt", effort="high", tools=tools, max_output_tokens=None)
    return res, seen


def test_consult_web_on_by_default(monkeypatch):
    res, seen = _run_consult(monkeypatch, WEB_TURN, "auto")
    assert res["status"] == "completed" and res["reply"] == "final guidance"
    assert res["tool_calls"] == ["web_search"]
    assert seen["env"]["DANUS_ROLE"] == "consult"
    assert seen["env"]["DANUS_EXECUTION_PROFILE"] == "consult_pi_login"
    assert "web_search" in seen["cmd"]


def test_consult_tools_none_is_sealed(monkeypatch):
    res, seen = _run_consult(monkeypatch, _msg_end("stop", "ok"), "none")
    assert res["status"] == "completed" and res["tool_calls"] == []
    assert "--no-tools" in seen["cmd"] and "--extension" not in seen["cmd"]


def test_consult_sealed_rejects_tool_call(monkeypatch):
    res, _ = _run_consult(monkeypatch, WEB_TURN, "none")
    assert res["status"] == "failed"


# ---- retry handling, diagnostics, failure artifacts -----------------------------

def _retry_then_ok():
    return "\n".join([
        _msg_end("error", errorMessage="529 overloaded"),
        _ev(type="auto_retry_start", attempt=1, maxAttempts=3, delayMs=2000,
            errorMessage="529 overloaded"),
        _ev(type="auto_retry_end", success=True, attempt=2),
        _msg_end("stop", "recovered guidance"),
    ])


def test_retried_provider_error_does_not_fail_the_consult():
    parsed = T._pi_parse(_retry_then_ok(), frozenset())
    assert parsed["error"] is None
    assert T._pi_text(parsed["final"]) == "recovered guidance"
    d = parsed["diagnostics"]
    assert d["assistant_errors"] == 1 and d["stop_reason"] == "stop"
    assert d["retries"] == [{"attempt": 1, "error": "529 overloaded", "success": True}]


def test_exhausted_retries_fail_with_provider_text():
    out = "\n".join([
        _msg_end("error", errorMessage="529 overloaded"),
        _ev(type="auto_retry_start", attempt=1, errorMessage="529 overloaded"),
        _ev(type="auto_retry_end", success=False, finalError="529 overloaded after 3 attempts"),
    ])
    parsed = T._pi_parse(out, frozenset())
    assert "gave up" in parsed["error"] and "529 overloaded after 3 attempts" in parsed["error"]


def test_final_error_message_is_reported_and_credentials_scrubbed():
    out = _msg_end("error", "partial", errorMessage="401 Authorization: Bearer abcdefghijklmnopqrstuv failed")
    parsed = T._pi_parse(out, frozenset())
    assert "stopReason='error'" in parsed["error"] and "401" in parsed["error"]
    stored = json.dumps([parsed["error"], parsed["diagnostics"]])  # what reaches the envelope
    assert "abcdefghijklmnop" not in stored and "<redacted>" in parsed["error"]


@pytest.mark.parametrize("stop", ["length", "maxTokens", "aborted", "weird"])
def test_non_stop_final_reasons_fail(stop):
    parsed = T._pi_parse(_msg_end(stop, "text"), frozenset())
    assert parsed["error"] and repr(stop) in parsed["error"]


def test_no_final_message_fails():
    assert "no final" in T._pi_parse("not json\n", frozenset())["error"]


def test_consult_envelope_carries_diagnostics_and_raw(monkeypatch):
    res, _ = _run_consult(monkeypatch, _retry_then_ok(), "none")
    assert res["status"] == "completed"
    assert res["diagnostics"]["retries"][0]["success"] is True
    assert res["diagnostics"]["exit_code"] == 0


def test_timeout_message_is_actionable(monkeypatch):
    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 5, output=b"partial-out", stderr="partial-err")
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(T.harness, "resolve_binary", lambda b: "pi")
    pi = T.PiLoginTransport("p/m", timeout=5)
    res = pi.consult("p", effort="high", tools="none", max_output_tokens=None)
    assert res["status"] == "failed" and "timed out after 5s" in res["error"] and "900" in res["error"]
    assert pi.last_raw == {"stdout": "partial-out", "stderr": "partial-err"}


def test_cli_failed_run_writes_partial_reply_and_raw_output(monkeypatch, tmp_path):
    from danus.strategy import cli
    bad = _msg_end("length", "a long but truncated reply")
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: types.SimpleNamespace(
        returncode=0, stdout=bad, stderr="warn-text"))
    monkeypatch.setattr(T.harness, "resolve_binary", lambda b: "pi")
    monkeypatch.setattr(T.harness, "pi_web_extension_path", lambda: "/x/web.ts")
    prompt, out, proj = tmp_path / "p.md", tmp_path / "out.md", tmp_path / "proj"
    prompt.write_text("hello")
    rc = cli.main(["--transport", "pi", "--tools", "none", "--file", str(prompt),
                   "--out", str(out), "--project", str(proj)])
    assert rc == 1
    md = out.read_text(encoding="utf-8")
    assert md.startswith("# consult FAILED") and "output limit" in md
    assert "partial reply" in md and "a long but truncated reply" in md and "UNVERIFIED" in md
    raws = list((proj / "spend").glob("consult-failed-*.stdout.jsonl"))
    assert len(raws) == 1 and "truncated reply" in raws[0].read_text(encoding="utf-8")
    assert list((proj / "spend").glob("consult-failed-*.stderr.txt"))[0].read_text() == "warn-text"
    assert str(raws[0]) in md
