"""The per-worker autonomous outer loop — the round driver.

Launched detached by ``danus start`` (``python -m danus.execution <worker_dir>``).
Self-contained. Each round runs ONE fresh Pi session
whose internal control loop (worker.md + the worker skills) drives toward a full
verified result — a round is *continue solving from persisted memory*, NOT one
increment. The round ends when codex's session ends (its stopping rule, the
per-round hard timeout, or it bails); the loop then relaunches a fresh session
that resumes from memory. Stops on the ``.stop`` flag (graceful, at a round
boundary), the project deadline, or a round backstop.

Config:
  - harness binary resolved via the shared ``danus.harness`` launcher
    (``DANUS_CODEX_BIN`` / ``CODEX_BIN`` alias / PATH);
  - all config read at CALL time from env (matches core/gateway/verify).

Env (all optional; tests inject these):
  DANUS_CODEX_BIN            codex binary (default "codex")
  DANUS_ROUND_BEAT           seconds to sleep between rounds (default 5)
  DANUS_ROUND_HARD_TIMEOUT   per-round hard timeout, seconds (default 14400 = 4h)
  DANUS_MAX_ROUNDS           round backstop, 0 = unlimited (default 0)
  DANUS_MAX_CONSEC_FAILURES  bail after this many consecutive failed rounds (default 5)
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from . import layout as L
from danus import harness

_FACT_ID_CHARS = frozenset("0123456789abcdef")


# --- the per-round prompt (continuation semantics; see worker.md) ----------- #

def kickoff(project: str, worker: str) -> str:
    return (
        f"You are worker '{worker}' on project '{project}'. Continue solving the "
        f"problem (this is a continuation round, not a fresh start).\n"
        f"1. Read TASK.md — your current assignment (which direction/subgoal is yours).\n"
        f"2. Follow AGENTS.md (worker.md) exactly — your standing contract (the adaptive "
        f"control loop, memory discipline, the fact_submit gate). Drive toward a full "
        f"verified result.\n"
        f"3. Resume from state: gm_search relevant findings + dead ends, read the fact "
        f"graph and the latest master_guidance — DO NOT restart from zero; build on what "
        f"is already there.\n"
        f"4. Keep going: assess -> pick skills adaptively -> act -> persist, repeatedly. "
        f"An open problem is not a reason to stop. Do NOT finalize prematurely.\n"
        f"5. Persist as you go: rough progress to local memory; shareable findings via "
        f"gm_add; any verified result via fact_submit."
    )


# --- config (read at call time) -------------------------------------------- #

# binary + model/effort defaults are resolved via the shared danus.harness
# launcher (DANUS_CODEX_BIN / DANUS_CODEX_MODEL / DANUS_CODEX_EFFORT).


# --- small helpers --------------------------------------------------------- #

def _read_role(wl: L.WorkerLayout) -> dict:
    out = {"MODEL": harness.resolve_model(),
           "THINKING": "high", "ROLE": "high", "DANUS_AUTHOR": wl.name}
    parsed = {}
    rp = wl.role
    if rp.exists():
        for line in rp.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                parsed[k.strip()] = v.strip()
    out.update(parsed)
    thinking = parsed.get("THINKING") or parsed.get("REASONING_EFFORT") or out["THINKING"]
    out["THINKING"] = thinking
    # Compatibility for old callers and worker homes not yet upgraded.
    out["REASONING_EFFORT"] = thinking
    return out


def _worker_identity(role: dict) -> dict:
    return {
        "harness": harness.PI,
        "model": role["MODEL"],
        "thinking": role.get("THINKING") or role.get("REASONING_EFFORT", "high"),
    }


def write_status(wl: L.WorkerLayout, **fields) -> None:
    """Atomic status write (so `danus status` never reads a half-written file)."""
    path = wl.status
    cur = {}
    if path.exists():
        try:
            cur = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            cur = {}
    cur.update(fields)
    cur["worker"] = wl.name
    cur["pid"] = os.getpid()
    cur["updated_at"] = time.time()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _deadline_passed(project_dir: Path) -> bool:
    f = project_dir / L.DEADLINE_FILE
    if not f.exists():
        return False
    try:
        return time.time() >= float(f.read_text().strip())
    except (ValueError, OSError):
        return False


def _parse_last_fact_id(log_path: Path) -> Optional[str]:
    """Read Pi JSONL and accept IDs only from successful fact_submit results."""

    def find_fact_id(value) -> Optional[str]:
        if isinstance(value, dict):
            candidate = value.get("fact_id")
            if (isinstance(candidate, str) and len(candidate) == 16
                    and all(c in _FACT_ID_CHARS for c in candidate)):
                return candidate
            for nested in value.values():
                found = find_fact_id(nested)
                if found:
                    return found
        elif isinstance(value, list):
            for nested in value:
                found = find_fact_id(nested)
                if found:
                    return found
        elif isinstance(value, str):
            try:
                decoded = json.loads(value)
            except (json.JSONDecodeError, TypeError):
                return None
            if decoded != value:
                return find_fact_id(decoded)
        return None

    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    last = None
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if (isinstance(event, dict)
                and event.get("type") == "tool_execution_end"
                and event.get("toolName") == "fact_submit"
                and event.get("isError") is False):
            last = find_fact_id(event.get("result")) or last
    return last


# --- one round ------------------------------------------------------------- #

class _Child:
    """Holds the running Pi subprocess so the SIGTERM handler can kill it."""
    proc: "subprocess.Popen | None" = None


def run_round(wl: L.WorkerLayout, role: dict, prompt: str, log_path: Path,
              hard_timeout: int) -> int:
    """Exec one Pi continuation session. Returns Pi's rc, 124 on
    hard-timeout (terminate → wait 10s → kill), or 127 if the Pi binary is
    missing."""
    wdir = wl.dir
    pi_bin = harness.resolve_binary(harness.PI)
    cmd = harness.build_command(
        harness.WORKER_JSON,
        backend=harness.PI,
        binary=pi_bin,
        model=role["MODEL"],
        thinking=role.get("THINKING") or role.get("REASONING_EFFORT", "high"),
        workdir=str(wdir),
        prompt=prompt,
    )
    diagnostic_path = log_path.with_suffix(".stderr.log")
    env = harness.subprocess_environment(pi_bin)
    env.update({
        "DANUS_ROLE": "worker",
        "DANUS_EXECUTION_PROFILE": harness.WORKER_JSON,
        "DANUS_PROJECT_DIR": str(wl.project_dir),
        "DANUS_AUTHOR": role.get("DANUS_AUTHOR") or wl.name,
    })
    with (open(log_path, "w", encoding="utf-8") as logf,
          open(diagnostic_path, "w", encoding="utf-8") as errf):
        try:
            _Child.proc = subprocess.Popen(
                cmd, stdout=logf, stderr=errf,
                stdin=subprocess.DEVNULL, cwd=str(wdir),
                env=env,
            )
        except FileNotFoundError:
            errf.write(f"[worker_loop] pi binary not found: {cmd[0]}\n")
            return 127
        try:
            return _Child.proc.wait(timeout=hard_timeout if hard_timeout > 0 else None)
        except subprocess.TimeoutExpired:
            _Child.proc.terminate()
            try:
                _Child.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                _Child.proc.kill()
            errf.write(f"[worker_loop] round hard-timeout after {hard_timeout}s\n")
            return 124
        finally:
            _Child.proc = None


# --- the loop -------------------------------------------------------------- #

def _cleanup_pid(wl: L.WorkerLayout) -> None:
    """Remove our own .pid if it still points at us (clean exit only)."""
    pf = wl.pid
    try:
        if pf.exists() and pf.read_text().strip() == str(os.getpid()):
            pf.unlink(missing_ok=True)
    except OSError:
        pass


def _highest_round(logs: Path) -> int:
    """Highest ``round_<N>.log`` already on disk (0 if none). A relaunch continues
    after it so earlier rounds' logs are never overwritten."""
    best = 0
    if logs.is_dir():
        for p in logs.iterdir():
            m = re.fullmatch(r"round_(\d+)\.log", p.name)
            if m:
                best = max(best, int(m.group(1)))
    return best


def main(worker_dir: str) -> int:
    wdir = Path(worker_dir).resolve()
    if not wdir.is_dir():
        print(f"worker dir not found: {wdir}", file=sys.stderr)
        return 2
    wl = L.WorkerLayout(wdir)
    project_dir = wl.project_dir
    project = wl.project
    worker = wl.name
    role = _read_role(wl)

    beat = float(os.environ.get("DANUS_ROUND_BEAT", "5"))
    hard_timeout = int(os.environ.get("DANUS_ROUND_HARD_TIMEOUT", "14400"))
    max_rounds = int(os.environ.get("DANUS_MAX_ROUNDS", "0"))
    max_fail = int(os.environ.get("DANUS_MAX_CONSEC_FAILURES", "5"))
    wl.logs.mkdir(parents=True, exist_ok=True)
    prompt = kickoff(project, worker)

    def _on_term(signum, _frame):
        if _Child.proc is not None:
            _Child.proc.terminate()
        write_status(wl, state="terminated")
        _cleanup_pid(wl)
        sys.exit(0)

    signal.signal(signal.SIGTERM, _on_term)

    identity = _worker_identity(role)
    # Round numbers continue across launches (logs are named by round), so a
    # restart never overwrites the previous run's evidence. ``--max-rounds`` /
    # DANUS_MAX_ROUNDS still caps the rounds run by THIS launch.
    base = _highest_round(wl.logs)
    write_status(wl, state="running", round=base, started_at=time.time(), **identity)
    rnd = base
    launched = 0
    consec_fail = 0
    try:
        while True:
            if wl.stop.exists():
                wl.stop.unlink(missing_ok=True)
                write_status(wl, state="stopped", **identity)
                break
            if _deadline_passed(project_dir):
                write_status(wl, state="deadline", **identity)
                break
            if max_rounds and launched >= max_rounds:
                write_status(wl, state="max_rounds", **identity)
                break

            rnd += 1
            launched += 1
            log_path = wl.logs / f"round_{rnd}.log"
            write_status(wl, state="running", round=rnd, round_started_at=time.time(), **identity)
            rc = run_round(wl, role, prompt, log_path, hard_timeout)
            write_status(
                wl, state="idle", round=rnd, last_round_at=time.time(),
                last_rc=rc, last_fact_id=_parse_last_fact_id(log_path), **identity,
            )

            if rc == 127:                    # Pi missing — do not spin
                write_status(wl, state="error", error="pi binary not found", **identity)
                return 127
            consec_fail = consec_fail + 1 if rc not in (0, 124) else 0
            if max_fail and consec_fail >= max_fail:
                write_status(wl, state="error", error=f"{consec_fail} consecutive failed rounds",
                             **identity)
                return 1

            if beat > 0:
                time.sleep(beat)
    finally:
        _cleanup_pid(wl)
    return 0
