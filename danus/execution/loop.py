"""The per-worker autonomous outer loop — the round driver.

Launched detached by ``danus start`` (``python -m danus.execution <worker_dir>``).
Self-contained. Each round runs ONE fresh Pi session
whose internal control loop (worker.md + the worker skills) drives toward a full
verified result — a round is *continue solving from persisted memory*, NOT one
increment. The round ends when Pi's session ends (its stopping rule, the
per-round hard timeout, or it bails); the loop then relaunches a fresh session
that resumes from memory. Stops on the ``.stop`` flag (graceful, at a round
boundary), the project deadline, or a round backstop.

Config:
  - harness binary resolved via the shared ``danus.harness`` launcher
    (``DANUS_PI_BIN`` / wrapper / PATH);
  - all config read at CALL time from env (matches core/gateway/verify).

Env (all optional; tests inject these):
  DANUS_PI_BIN               Pi binary (default repo wrapper ``bin/pi``)
  DANUS_ROUND_BEAT           seconds to sleep between rounds (default 5)
  DANUS_ROUND_HARD_TIMEOUT   per-round hard timeout, seconds (default 14400 = 4h)
  DANUS_MAX_ROUNDS           round backstop, 0 = unlimited (default 0)
  DANUS_MAX_CONSEC_FAILURES  bail after this many consecutive failed rounds (default 5)
  DANUS_ERROR_BACKOFF_MAX    max backoff sleep (s) after failed rounds (default 300)
  DANUS_IDLE_BACKOFF_MAX     max backoff sleep (s) after idle spin rounds (default 300)
  DANUS_LOG_COMPACT          "1" (default) strips streaming/duplicate Pi JSONL events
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
from typing import Any, Dict, Optional, Tuple

from . import layout as L
from . import scaffold as S
from danus import harness

_FACT_ID_CHARS = frozenset("0123456789abcdef")
_COMPACT_DROP_TYPES = frozenset({
    "message_update",
    "message_start",
    "turn_end",
    "agent_end",
})
_TERMINAL_ERROR_STOPS = frozenset({"error", "aborted"})


# --- the per-round prompt (continuation semantics; see worker.md) ----------- #

def kickoff(project: str, worker: str) -> str:
    return (
        f"You are worker '{worker}' on project '{project}'. Continue solving the "
        f"problem (this is a continuation round, not a fresh start).\n"
        f"1. Read TASK.md and PROBLEM.md inside your workspace — your current "
        f"assignment and the fixed problem statement.\n"
        f"2. Follow your worker contract (AGENTS.md / worker.md) exactly — the "
        f"adaptive control loop, memory discipline, workspace boundary, and the "
        f"fact_submit gate. Drive toward a full verified result.\n"
        f"3. Resume from shared state via MCP tools: gm_search relevant findings, "
        f"dead ends, and the latest master_guidance; use fact_search and fact_open "
        f"for verified facts — DO NOT traverse parent directories to read shared "
        f"stores directly and DO NOT restart from zero.\n"
        f"4. Keep going: assess -> pick worker skills adaptively -> act -> persist, "
        f"repeatedly. Keep any short sanity-check scratch scripts inside "
        f"local_memory/scratch/. An open problem is not a reason to stop; however, "
        f"if TASK.md is already completely discharged by active verified facts and "
        f"no new guidance has arrived, verify once and end the round cleanly "
        f"without spamming gm_add.\n"
        f"5. Persist as you go: rough progress to local_memory/; shareable findings "
        f"via gm_add (never master_guidance/elaboration/verification); any verified "
        f"result via fact_submit."
    )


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


def _find_fact_id(value: Any) -> Optional[str]:
    if isinstance(value, dict):
        if value.get("accepted") is False:
            return None
        candidate = value.get("fact_id")
        if (isinstance(candidate, str) and len(candidate) == 16
                and all(c in _FACT_ID_CHARS for c in candidate)):
            return candidate
        for nested in value.values():
            found = _find_fact_id(nested)
            if found:
                return found
    elif isinstance(value, list):
        for nested in value:
            found = _find_fact_id(nested)
            if found:
                return found
    elif isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return None
        if decoded != value:
            return _find_fact_id(decoded)
    return None


def _analyze_round_log(log_path: Path) -> Dict[str, Any]:
    """Stream-parse a Pi JSONL round log for fact_id, stopReason, errors, and progress."""
    last_fact_id: Optional[str] = None
    final_stop_reason: Optional[str] = None
    last_error: Optional[str] = None
    assistant_messages = 0
    had_progress = False
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if not line.startswith("{"):
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                etype = event.get("type")
                if etype == "tool_execution_end" and event.get("isError") is False:
                    tool_name = event.get("toolName")
                    if tool_name in ("fact_submit", "gm_add"):
                        had_progress = True
                    if tool_name == "fact_submit":
                        last_fact_id = _find_fact_id(event.get("result")) or last_fact_id
                elif etype == "message_end":
                    msg = event.get("message")
                    if isinstance(msg, dict) and msg.get("role") == "assistant":
                        assistant_messages += 1
                        sr = msg.get("stopReason")
                        if isinstance(sr, str) and sr:
                            final_stop_reason = sr
                        if sr in _TERMINAL_ERROR_STOPS:
                            err = msg.get("errorMessage") or sr
                            last_error = " ".join(str(err).split())[:300]
                        elif sr == "stop":
                            last_error = None
    except OSError:
        pass
    return {
        "last_fact_id": last_fact_id,
        "final_stop_reason": final_stop_reason,
        "last_error": last_error,
        "assistant_messages": assistant_messages,
        "had_progress": had_progress,
    }


def _parse_last_fact_id(log_path: Path) -> Optional[str]:
    """Read Pi JSONL and accept IDs only from successful fact_submit results."""
    return _analyze_round_log(log_path)["last_fact_id"]


def _compact_round_log(log_path: Path) -> bool:
    """Strip streaming delta and duplicate full-history JSONL events in place.

    Preserves ``session``, ``agent_start``, ``turn_start``, ``message_end``,
    ``tool_execution_start``, ``tool_execution_end``, error events, and any
    non-JSON lines. Cuts Pi round-log size by ~80-90% without losing audit data.
    """
    flag = os.environ.get("DANUS_LOG_COMPACT", "1").strip().lower()
    if flag in ("0", "false", "no", "off") or not log_path.is_file():
        return False
    tmp = log_path.with_suffix(log_path.suffix + ".compact.tmp")
    dropped = 0
    try:
        with (open(log_path, "r", encoding="utf-8", errors="replace") as src,
              open(tmp, "w", encoding="utf-8") as dst):
            for line in src:
                drop = False
                if line.startswith("{"):
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        event = None
                    if isinstance(event, dict) and event.get("type") in _COMPACT_DROP_TYPES:
                        drop = True
                if drop:
                    dropped += 1
                else:
                    dst.write(line)
        if dropped > 0:
            os.replace(tmp, log_path)
            return True
        tmp.unlink(missing_ok=True)
        return False
    except OSError:
        tmp.unlink(missing_ok=True)
        return False


def _stat_sig(path: Path) -> Tuple[int, int]:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (0, 0)


def _work_fingerprint(wl: L.WorkerLayout) -> Tuple[Any, ...]:
    """Cheap filesystem fingerprint of inputs that should wake an idle worker."""
    facts_dir = wl.project_dir / "fact_graph" / "facts"
    fact_count = 0
    try:
        if facts_dir.is_dir():
            fact_count = sum(1 for p in facts_dir.iterdir() if p.suffix == ".md")
    except OSError:
        fact_count = 0
    return (
        _stat_sig(wl.task),
        _stat_sig(wl.project_dir / "PROBLEM.md"),
        _stat_sig(wl.project_dir / "global_memory" / "master_guidance.jsonl"),
        _stat_sig(facts_dir),
        fact_count,
    )


def _terminate_child(proc: Any, *, force: bool = False) -> None:
    """Signal the round child's process group when available, else the child."""
    pid = getattr(proc, "pid", None)
    if os.name != "nt" and isinstance(pid, int) and pid > 0 and hasattr(os, "killpg"):
        sig = signal.SIGKILL if force else signal.SIGTERM
        try:
            os.killpg(pid, sig)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    if force:
        proc.kill()
    else:
        proc.terminate()


def _sleep_interruptible(
    seconds: float,
    wl: L.WorkerLayout,
    project_dir: Path,
    wake_fp: Optional[Tuple[Any, ...]] = None,
) -> None:
    """Sleep in <=1s slices so .stop, deadline, or new task/guidance wakes fast."""
    if seconds <= 0:
        return
    end = time.monotonic() + seconds
    while True:
        if wl.stop.exists() or _deadline_passed(project_dir):
            return
        if wake_fp is not None and _work_fingerprint(wl) != wake_fp:
            return
        rem = end - time.monotonic()
        if rem <= 0:
            return
        time.sleep(min(1.0, rem))


# --- one round ------------------------------------------------------------- #

class _Child:
    """Holds the running Pi subprocess so the SIGTERM handler can kill it."""
    proc: "subprocess.Popen | None" = None


def _resolve_worker_assets(wl: L.WorkerLayout) -> Tuple[Optional[str], Optional[str]]:
    contract = wl.dir / "AGENTS.md"
    if not contract.exists():
        fallback = L.worker_md()
        contract = fallback if fallback.exists() else contract
    skills = wl.dir / ".agents" / "skills"
    if not skills.exists():
        fallback_skills = L.worker_skills_dir()
        skills = fallback_skills if fallback_skills.exists() else skills
    return (
        str(contract) if contract.exists() else None,
        str(skills) if skills.exists() else None,
    )


def run_round(wl: L.WorkerLayout, role: dict, prompt: str, log_path: Path,
              hard_timeout: int) -> int:
    """Exec one Pi continuation session. Returns Pi's rc, 124 on
    hard-timeout (terminate → wait 10s → kill), or 127 if the Pi binary is
    missing."""
    wdir = wl.dir
    pi_bin = harness.resolve_binary(harness.PI)
    contract_file, skills_dir = _resolve_worker_assets(wl)
    cmd = harness.build_command(
        harness.WORKER_JSON,
        backend=harness.PI,
        binary=pi_bin,
        model=role["MODEL"],
        thinking=role.get("THINKING") or role.get("REASONING_EFFORT", "high"),
        workdir=str(wdir),
        prompt=prompt,
        contract_file=contract_file,
        skills_dir=skills_dir,
    )
    diagnostic_path = log_path.with_suffix(".stderr.log")
    env = harness.subprocess_environment(pi_bin)
    env.update({
        "DANUS_ROLE": "worker",
        "DANUS_EXECUTION_PROFILE": harness.WORKER_JSON,
        "DANUS_PROJECT_DIR": str(wl.project_dir),
        "DANUS_AUTHOR": role.get("DANUS_AUTHOR") or wl.name,
    })
    popen_kwargs: Dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "cwd": str(wdir),
        "env": env,
    }
    if os.name != "nt":
        popen_kwargs["start_new_session"] = True
    with (open(log_path, "w", encoding="utf-8") as logf,
          open(diagnostic_path, "w", encoding="utf-8") as errf):
        try:
            _Child.proc = subprocess.Popen(
                cmd, stdout=logf, stderr=errf, **popen_kwargs,
            )
        except FileNotFoundError:
            errf.write(f"[worker_loop] pi binary not found: {cmd[0]}\n")
            return 127
        try:
            return _Child.proc.wait(timeout=hard_timeout if hard_timeout > 0 else None)
        except subprocess.TimeoutExpired:
            _terminate_child(_Child.proc, force=False)
            try:
                _Child.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                _terminate_child(_Child.proc, force=True)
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
    error_backoff_max = float(os.environ.get("DANUS_ERROR_BACKOFF_MAX", "300"))
    idle_backoff_max = float(os.environ.get("DANUS_IDLE_BACKOFF_MAX", "300"))
    wl.logs.mkdir(parents=True, exist_ok=True)
    S.ensure_problem_link(wl)
    prompt = kickoff(project, worker)

    def _on_term(signum, _frame):
        if _Child.proc is not None:
            _terminate_child(_Child.proc, force=False)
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
    consec_idle = 0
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

            S.ensure_problem_link(wl)
            fp_before = _work_fingerprint(wl)
            rnd += 1
            launched += 1
            log_path = wl.logs / f"round_{rnd}.log"
            write_status(wl, state="running", round=rnd, round_started_at=time.time(), **identity)
            rc = run_round(wl, role, prompt, log_path, hard_timeout)
            info = _analyze_round_log(log_path)
            _compact_round_log(log_path)
            fp_after = _work_fingerprint(wl)

            api_error_round = (
                rc == 0
                and info["final_stop_reason"] in _TERMINAL_ERROR_STOPS
                and not info["had_progress"]
            )
            round_failed = (rc not in (0, 124)) or api_error_round

            if round_failed:
                consec_fail += 1
                consec_idle = 0
            else:
                consec_fail = 0
                if (rc == 0 and info["assistant_messages"] > 0
                        and not info["had_progress"] and fp_after == fp_before):
                    consec_idle += 1
                else:
                    consec_idle = 0

            status_fields: Dict[str, Any] = {
                "state": "idle",
                "round": rnd,
                "last_round_at": time.time(),
                "last_rc": rc,
                "last_stop_reason": info["final_stop_reason"],
                "last_error": info["last_error"],
                "consec_fail": consec_fail,
                "idle_rounds": consec_idle,
                **identity,
            }
            if info["last_fact_id"] is not None:
                status_fields["last_fact_id"] = info["last_fact_id"]
            write_status(wl, **status_fields)

            if rc == 127:                    # Pi missing — do not spin
                write_status(wl, state="error", error="pi binary not found", **identity)
                return 127
            if max_fail and consec_fail >= max_fail:
                detail = info["last_error"] or f"rc={rc}"
                write_status(
                    wl, state="error",
                    error=f"{consec_fail} consecutive failed rounds ({detail})",
                    **identity,
                )
                return 1

            if beat > 0:
                if consec_fail > 0 and error_backoff_max > 0:
                    delay = min(error_backoff_max, beat * (2 ** min(consec_fail, 6)))
                    _sleep_interruptible(delay, wl, project_dir)
                elif consec_idle >= 2 and idle_backoff_max > 0:
                    delay = min(idle_backoff_max, beat * (2 ** min(consec_idle - 1, 6)))
                    _sleep_interruptible(delay, wl, project_dir, wake_fp=fp_after)
                else:
                    time.sleep(beat)
    finally:
        _cleanup_pid(wl)
    return 0
