"""No live processes: search must respect execution-profile boundaries."""
import pytest

from danus import harness


def test_web_search_profiles(monkeypatch):
    monkeypatch.setenv("DANUS_WEB_SEARCH_BACKEND", "mwmbl")
    monkeypatch.delenv("DANUS_PI_WEB_SEARCH_EXTENSION", raising=False)
    for profile in harness.EXECUTION_PROFILES:
        cmd = harness.build_command(profile, backend="pi", binary="pi", model="local/test",
                                    thinking="low", workdir="/tmp/test", prompt="test")
        if profile == harness.AUTHOR_OFFLINE_TEXT:
            assert "--no-tools" in cmd and "--extension" not in cmd
            assert not any("web-search" in item for item in cmd)
        else:
            assert harness.pi_web_extension_path() in cmd
            if profile != harness.WORKER_JSON:
                tools = cmd[cmd.index("--tools") + 1].split(",")
                assert "web_search" in tools
                assert not set(tools) & {"write", "edit", "bash", "gm_add", "fact_submit"}


def test_web_search_defaults_to_codex_cli(monkeypatch):
    monkeypatch.delenv("DANUS_WEB_SEARCH_BACKEND", raising=False)
    monkeypatch.delenv("DANUS_PI_WEB_SEARCH_EXTENSION", raising=False)
    extension = harness.pi_web_extension_path()
    assert extension.endswith(".pi/extensions/web-search/index.ts")
    cmd = harness.pi_verifier_command("pi", "local/test", "low", "test")
    assert extension in cmd
    assert cmd[cmd.index("--tools") + 1] == "read,search_arxiv_theorems,read_paper_source,web_search"


@pytest.mark.parametrize("backend", ["off", "unknown"])
def test_web_search_cannot_be_disabled_or_misconfigured(monkeypatch, backend):
    monkeypatch.setenv("DANUS_WEB_SEARCH_BACKEND", backend)
    monkeypatch.delenv("DANUS_PI_WEB_SEARCH_EXTENSION", raising=False)
    with pytest.raises(RuntimeError, match="not allowed for research profiles"):
        harness.pi_web_extension_path()
    with pytest.raises(RuntimeError, match="not allowed for research profiles"):
        harness.pi_verifier_command("pi", "local/test", "low", "test")


def test_web_search_override_and_offline_isolation(monkeypatch, tmp_path):
    override = str(tmp_path / "search.ts")
    monkeypatch.setenv("DANUS_PI_WEB_SEARCH_EXTENSION", override)
    assert harness.pi_web_extension_path() == override
    assert override not in harness.pi_author_offline_command("pi", "local/test", "low")
