"""Main launch routing and trust checks without running a model."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(os.name == "nt", reason="Bash launcher runs under Linux/WSL")


def launch(tmp_path, model="local-qwen/test", thinking="low"):
    root = tmp_path / "deployment with spaces"
    for folder in ("bin", "scripts"):
        (root / folder).mkdir(parents=True)
    shutil.copy2(ROOT / "bin/danus-main", root / "bin/danus-main")
    (root / "scripts/env.sh").write_text(
        'DANUS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"\n'
        'export DANUS_ROOT\n'
    )
    pi = root / "bin/pi"
    pi.write_text(
        '#!/usr/bin/env python3\nimport json, os, sys\n'
        'print(json.dumps({"args": sys.argv[1:], "cwd": os.getcwd(), '
        '"role": os.environ.get("DANUS_ROLE"), '
        '"profile": os.environ.get("DANUS_EXECUTION_PROFILE"), '
        '"project": os.environ.get("DANUS_PROJECT_DIR")}))\n'
    )
    pi.chmod(0o755)
    env = {**os.environ, "DANUS_PI_MAIN_MODEL": model,
           "DANUS_PI_MAIN_THINKING": thinking, "DANUS_ROLE": "worker",
           "DANUS_PROJECT_DIR": "/wrong/project", "DANUS_PI_HIGH_MODEL": "wrong/model"}
    return subprocess.run(["bash", str(root / "bin/danus-main")], cwd=tmp_path,
                          env=env, capture_output=True, text=True), root


def test_main_launch_from_elsewhere_preserves_trust_and_role(tmp_path):
    result, root = launch(tmp_path)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data == {"args": ["--model", "local-qwen/test", "--thinking", "low"],
                    "cwd": str(root), "role": "main",
                    "profile": "main_interactive", "project": None}


@pytest.mark.parametrize("model,thinking", [("", "low"), ("local/test", ""),
                                            ("local/test", "invalid")])
def test_main_requires_independent_valid_assignment(tmp_path, model, thinking):
    result, _ = launch(tmp_path, model, thinking)
    assert result.returncode != 0
    assert not result.stdout


def test_main_model_can_be_changed_without_worker_changes(tmp_path):
    result, _ = launch(tmp_path, "other-provider/other-model", "high")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["args"] == [
        "--model", "other-provider/other-model", "--thinking", "high"]
