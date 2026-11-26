"""Pytest gate for the worker proving skills and worker contract conformance."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_conformance():
    path = Path(__file__).resolve().parents[3] / "agents" / "skills" / "worker" / "check_conformance.py"
    spec = importlib.util.spec_from_file_location("worker_check_conformance", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_worker_skills_and_contract_conform():
    mod = _load_conformance()
    problems = mod.check_all()
    assert problems == [], f"Worker skill/contract conformance failed:\n" + "\n".join(problems)
