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
