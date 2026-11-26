"""Offline command-contract tests for the harness-neutral launch seam."""

from __future__ import annotations

import pytest

from danus import codex, harness


def test_profiles_are_explicit_and_stable():
    assert harness.EXECUTION_PROFILES == (
        "worker_json",
        "verifier_text",
        "author_offline_text",
        "author_networked_text",
    )


def test_worker_profile_preserves_codex_command():
    assert harness.build_command(
        harness.WORKER_JSON,
        binary="/x/codex",
        model="m",
        thinking="high",
        workdir="/worker",
        prompt="go",
    ) == [
        "/x/codex", "exec", "--model", "m", "--config",
        'model_reasoning_effort="high"', "-C", "/worker",
        "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox",
        "go",
    ]


def test_verifier_profile_preserves_codex_command():
    command = harness.build_command(
        harness.VERIFIER_TEXT,
        binary="codex",
        model="m",
        thinking="xhigh",
        workdir="/verify",
        prompt="verify",
        mcp_config="mcp-config",
    )
    assert command[6:] == [
        "-C", "/verify", "--skip-git-repo-check", "-c", "mcp-config",
        "--dangerously-bypass-approvals-and-sandbox", "verify",
    ]


def test_pi_verifier_is_fresh_and_read_only():
    command = harness.build_command(
        harness.VERIFIER_TEXT,
        backend=harness.PI,
        binary="/x/pi",
        model="local-qwen/verifier",
        thinking="low",
        workdir="/verify",
        prompt="verify",
        extension="/repo/danus-tools/index.ts",
        web_extension="/repo/web-search/index.ts",
        contract_file="/verify/AGENTS.md",
        skills_dir="/verify/.agents/skills",
    )
    assert command == [
        "/x/pi", "--mode", "json", "--print", "--no-session", "--approve",
        "--no-context-files", "--no-skills", "--no-prompt-templates", "--no-themes",
        "--no-extensions", "--extension", "/repo/danus-tools/index.ts",
        "--extension", "/repo/web-search/index.ts",
        "--append-system-prompt", "/verify/AGENTS.md",
        "--skill", "/verify/.agents/skills",
        "--tools", "read,search_arxiv_theorems,read_paper_source,web_search", "--model",
        "local-qwen/verifier", "--thinking", "low", "verify",
    ]


def test_pi_worker_isolates_context_and_skills():
    command = harness.build_command(
        harness.WORKER_JSON,
        backend=harness.PI,
        binary="/x/pi",
        model="local-qwen/worker",
        thinking="high",
        workdir="/worker",
        prompt="go",
        extension="/repo/danus-tools/index.ts",
        web_extension="/repo/web-search/index.ts",
        contract_file="/worker/AGENTS.md",
        skills_dir="/worker/.agents/skills",
    )
    assert command == [
        "/x/pi", "--mode", "json", "--print", "--no-session", "--approve",
        "--no-context-files", "--no-skills", "--no-prompt-templates", "--no-themes",
        "--no-extensions", "--extension", "/repo/danus-tools/index.ts",
        "--extension", "/repo/web-search/index.ts",
        "--append-system-prompt", "/worker/AGENTS.md",
        "--skill", "/worker/.agents/skills",
        "--model", "local-qwen/worker", "--thinking", "high", "go",
    ]


def test_author_profiles_preserve_codex_commands():
    offline = harness.build_command(
        harness.AUTHOR_OFFLINE_TEXT,
        binary="codex",
        model="m",
        thinking="xhigh",
    )
    assert offline[6:] == [
        "--sandbox", "read-only", "--skip-git-repo-check", "-",
    ]

    networked = harness.build_command(
        harness.AUTHOR_NETWORKED_TEXT,
        binary="codex",
        model="m",
        thinking="xhigh",
        mcp_config="mcp-config",
    )
    assert networked[6:] == [
        "-c", "mcp-config", "--config", "tools.web_search=true",
        "--dangerously-bypass-approvals-and-sandbox",
        "--skip-git-repo-check", "-",
    ]


def test_pi_offline_author_is_context_and_tool_free():
    assert harness.build_command(
        harness.AUTHOR_OFFLINE_TEXT,
        backend=harness.PI,
        binary="/x/pi",
        model="local-qwen/author",
        thinking="low",
    ) == [
        "/x/pi", "--print", "--no-session", "--no-tools",
        "--no-context-files", "--no-skills", "--no-extensions",
        "--no-prompt-templates", "--no-themes", "--model",
        "local-qwen/author", "--thinking", "low",
    ]
    json_cmd = harness.build_command(
        harness.AUTHOR_OFFLINE_TEXT,
        backend=harness.PI,
        binary="/x/pi",
        model="local-qwen/author",
        thinking="low",
        json_mode=True,
    )
    assert json_cmd[:4] == ["/x/pi", "--mode", "json", "--print"]


def test_pi_networked_author_has_only_explicit_read_only_extensions():
    command = harness.build_command(
        harness.AUTHOR_NETWORKED_TEXT,
        backend=harness.PI,
        binary="/x/pi",
        model="local-qwen/reference",
        thinking="low",
        extension="/repo/danus-tools/index.ts",
        web_extension="/repo/web-search/index.ts",
    )
    assert command == [
        "/x/pi", "--print", "--no-session", "--approve",
        "--no-context-files", "--no-skills", "--no-extensions",
        "--extension", "/repo/danus-tools/index.ts",
        "--extension", "/repo/web-search/index.ts", "--no-prompt-templates",
        "--no-themes", "--tools", "search_arxiv_theorems,read_paper_source,web_search", "--model",
        "local-qwen/reference", "--thinking", "low",
    ]
    assert not {"read", "write", "edit", "bash"}.intersection(
        command[command.index("--tools") + 1].split(","))


def test_pi_networked_author_accepts_explicit_web_extension_override():
    command = harness.build_command(
        harness.AUTHOR_NETWORKED_TEXT, backend=harness.PI, binary="pi",
        model="m", thinking="low", extension="danus.ts",
        web_extension="web.ts",
    )
    assert command.count("--extension") == 2
    assert command[command.index("--tools") + 1] == "search_arxiv_theorems,read_paper_source,web_search"


def test_profile_validation_fails_before_launch():
    with pytest.raises(ValueError, match="unknown execution profile"):
        harness.build_command("not-a-profile")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="prompt is required"):
        harness.build_command(
            harness.WORKER_JSON,
            binary="codex",
            model="m",
            thinking="high",
            workdir="/worker",
        )


def test_codex_module_is_a_compatibility_shim():
    assert codex.resolve_bin is harness.resolve_binary
    assert codex.model is harness.resolve_model
    assert codex.effort is harness.resolve_thinking
    assert codex.subprocess_env is harness.subprocess_environment
    assert codex.exec_cmd is harness.codex_exec_command


def test_pi_author_networked_json_mode():
    cmd = harness.build_command(
        harness.AUTHOR_NETWORKED_TEXT,
        backend=harness.PI,
        binary="/usr/local/bin/pi",
        model="openai/gpt-5.4",
        thinking="high",
        extension="/tmp/danus-tools.ts",
        web_extension="/tmp/web-search.ts",
        json_mode=True,
    )
    assert cmd[:3] == ["/usr/local/bin/pi", "--mode", "json"]
    assert "read_paper_source" in cmd[cmd.index("--tools") + 1]
