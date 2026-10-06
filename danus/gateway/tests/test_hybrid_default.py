"""Hybrid retrieval is the default; a missing TypeSafe key falls back to BM25."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from danus.core import FactGraph
from danus.gateway import hybrid_retrieval as hr


def _project(d: str) -> Path:
    root = Path(d)
    FactGraph(root).add(problem_id="P", author="w", statement="Every even perfect number has the form 2^(p-1)(2^p-1).",
                        proof="Euclid-Euler.")
    return root


def test_missing_config_file_means_hybrid_enabled():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        assert hr.load_config(root) == hr.HybridConfig()
        assert hr.hybrid_is_enabled(root) is True


def test_explicit_opt_out_disables_hybrid():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / hr.CONFIG_NAME).write_text(json.dumps({"version": hr.CONFIG_VERSION, "enabled": False}))
        assert hr.load_config(root) is None
        assert hr.hybrid_is_enabled(root) is False


def test_search_without_key_uses_classical_ranking(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.setattr(hr, "_REPO_ROOT", Path(tempfile.mkdtemp()))  # no config/pi.env to read
    with tempfile.TemporaryDirectory() as d:
        root = _project(d)
        out = hr.hybrid_fact_search(FactGraph(root), "even perfect number", root)
        assert out["results"], out
        assert "missing_api_key" in json.dumps(out)
