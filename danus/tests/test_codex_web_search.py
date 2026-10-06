"""CLI search evidence validation and owned subprocess failure handling."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import subprocess
import threading
import time

import pytest

spec = importlib.util.spec_from_file_location("codex_web_search", Path(__file__).resolve().parents[2] / "scripts/codex_web_search.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)
HIT = {"title": "Paper", "url": "https://arxiv.org/abs/1706.03762", "snippet": "Source summary"}


def transcript(results=None, search=True, extra=None):
    rows = []
    if search:
        rows.append({"type": "item.completed", "item": {"type": "web_search", "action": {"type": "search", "query": "paper"}}})
    rows += extra or []
    rows += [{"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps({"results": results if results is not None else [HIT]})}}, {"type": "turn.completed"}]
    return "\n".join(map(json.dumps, rows)).encode()


def test_search_evidence_and_untrusted_provenance():
    result = bridge.parse_output(transcript(), 1, "gpt-5.6-luna")
    assert result["status"] == "ok" and result["untrusted"]
    assert result["evidence"]["web_search_calls"] == 1
    assert result["results"][0]["source"]["evidence_kind"] == "agent_selected_search_result"


def test_generated_result_without_search_is_rejected():
    assert bridge.parse_output(transcript(search=False), 1, "luna")["error"] == "no_search_evidence"


@pytest.mark.parametrize("kind", ["command_execution", "file_change", "mcp_tool_call"])
def test_unexpected_tools_rejected(kind):
    raw = transcript(extra=[{"type": "item.completed", "item": {"type": kind}}])
    assert bridge.parse_output(raw, 1, "luna")["error"] == "unexpected_tool"


@pytest.mark.parametrize("hit", [{**HIT, "url": "file:///secret"}, {**HIT, "url": "https://user:password@example.org"}, {**HIT, "title": "x" * 301}, {**HIT, "snippet": 1}, {**HIT, "extra": True}])
def test_invalid_results_never_escape(hit):
    result = bridge.parse_output(transcript([hit]), 1, "luna")
    assert result["status"] == "error" and result["results"] == []


def test_failed_or_incomplete_turn_rejected():
    assert bridge.parse_output(transcript(extra=[{"type": "turn.failed"}]), 1, "luna")["error"] == "agent_failed"
    assert bridge.parse_output(b'{"type":"turn.started"}', 1, "luna")["error"] == "incomplete_turn"
    assert bridge.parse_output(b"not json", 1, "luna")["status"] == "error"


def fake_cli(monkeypatch, tmp_path, body):
    program = tmp_path / "fake_cli.py"
    program.write_text(body, encoding="utf-8")
    observed = {}
    def command(binary, model, thinking, schema):
        observed["cwd"] = schema.parent
        return [sys.executable, str(program)]
    monkeypatch.setattr(bridge, "command", command)
    return observed


def test_real_subprocess_isolated_and_cleaned(monkeypatch, tmp_path):
    monkeypatch.setenv("DANUS_SECRET", "must-not-leak")
    body = "import os,sys\nassert 'DANUS_SECRET' not in os.environ\nassert os.path.basename(os.getcwd()).startswith('danus-codex-search-')\nassert 'query' in sys.stdin.read()\nsys.stdout.buffer.write(" + repr(transcript()) + ")"
    observed = fake_cli(monkeypatch, tmp_path, body)
    assert bridge.run_search({"query": "paper", "count": 1})["status"] == "ok"
    assert not observed["cwd"].exists()


@pytest.mark.parametrize("case", ["timeout", "cancelled", "output_too_large", "cli_failed"])
def test_subprocess_failures_are_bounded_and_clean(monkeypatch, tmp_path, case):
    body = "import sys,time\nsys.stdin.read()\n"
    body += "sys.exit(3)" if case == "cli_failed" else "sys.stdout.write('x'*200000);sys.stdout.flush();time.sleep(5)" if case == "output_too_large" else "time.sleep(5)"
    observed = fake_cli(monkeypatch, tmp_path, body)
    monkeypatch.setattr(bridge, "TIMEOUT", .3 if case == "timeout" else 3)
    monkeypatch.setattr(bridge, "MAX_OUTPUT", 8192)
    cancelled = threading.Event()
    timer = threading.Timer(.2, cancelled.set) if case == "cancelled" else None
    if timer:
        timer.start()
    try:
        result = bridge.run_search({"query": "paper"}, cancelled)
        assert result["error"] == case and result["results"] == []
        assert not observed["cwd"].exists()
    finally:
        if timer:
            timer.cancel()


def test_missing_cli_is_honest():
    assert bridge.run_search({"query": "paper", "binary": "/nonexistent/codex"})["error"] == "cli_unavailable"


@pytest.mark.skipif(os.name == "nt", reason="Executable fixture uses a POSIX shebang")
@pytest.mark.parametrize("parent_eof", [False, True])
def test_bridge_parent_pipe_lifecycle(tmp_path, parent_eof):
    marker = tmp_path / "started"
    fake = tmp_path / "codex"
    body = "#!/usr/bin/env python3\nimport sys,time\nfrom pathlib import Path\nsys.stdin.read()\n"
    body += f"Path({str(marker)!r}).write_text('started')\n"
    body += "time.sleep(30)\n" if parent_eof else "sys.stdout.buffer.write(" + repr(transcript()) + ")\n"
    fake.write_text(body, encoding="utf-8")
    fake.chmod(0o700)
    proc = subprocess.Popen([sys.executable, "-I", "-u", spec.origin], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        proc.stdin.write(json.dumps({"query": "paper", "binary": str(fake)}).encode() + b"\n")
        proc.stdin.flush()
        deadline = time.monotonic() + 5
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert marker.exists()
        if parent_eof:
            proc.stdin.close()
        proc.wait(timeout=5)  # Success must exit even with the parent's stdin open.
        assert proc.returncode == 0, proc.stderr.read()
        result = json.loads(proc.stdout.read())
        assert result.get("error") == "cancelled" if parent_eof else result["status"] == "ok"
        assert proc.stderr.read() == b""
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            stream.close()
