"""Small shared helpers: UTC timestamps and append-only JSONL I/O.

Append-only JSONL is the memory mechanism used across all three core stores.

Concurrency: several worker/gateway processes append to the same files. A plain
``open("a")`` write is only atomic on a local POSIX filesystem; on network-backed
mounts (for example WSL's ``/mnt/c``, which is 9p) concurrent appends overwrite one
another, silently losing records and leaving torn fragments. Writers therefore take
an exclusive advisory lock (``flock`` on a ``<file>.lock`` sidecar) around each
append. The lock only protects against other writers that use it, so every
appender must go through :func:`append_text_locked`.

Reading is tolerant: a torn or non-UTF-8 line is skipped (and counted) instead of
making the whole store unreadable.
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

try:  # POSIX only; Windows-native runs fall back to an unlocked append.
    import fcntl
except ImportError:  # pragma: no cover - exercised only on Windows
    fcntl = None  # type: ignore[assignment]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def _append_lock(path: Path) -> Iterator[None]:
    if fcntl is None:
        yield
        return
    lock_path = path.with_name(path.name + ".lock")
    with open(lock_path, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def append_text_locked(path: Path, text: str) -> None:
    """Append ``text`` to ``path`` as one locked, fully-written, fsynced write."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    with _append_lock(path):
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o666)
        try:
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)


def append_jsonl(path: Path, payload: Dict[str, Any]) -> None:
    append_text_locked(path, json.dumps(payload, ensure_ascii=False) + "\n")


def read_jsonl_report(path: Path) -> Tuple[List[Dict[str, Any]], int]:
    """Return ``(rows, skipped)``: every well-formed JSON object line, and the number
    of non-blank lines skipped because they were not valid UTF-8, not valid JSON, or
    not an object."""
    path = Path(path)
    if not path.exists():
        return [], 0
    rows: List[Dict[str, Any]] = []
    skipped = 0
    for raw in path.read_bytes().split(b"\n"):
        raw = raw.strip()
        if not raw:
            continue
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            skipped += 1
            continue
        if isinstance(payload, dict):
            rows.append(payload)
        else:
            skipped += 1
    return rows, skipped


def iter_jsonl(path: Path) -> Iterator[Dict[str, Any]]:
    yield from read_jsonl_report(path)[0]


def read_jsonl(path: Path) -> list:
    return read_jsonl_report(path)[0]
