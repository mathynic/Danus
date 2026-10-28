"""Tolerant JSONL reads and locked appends (the 9p/WSL lost-write failure mode)."""

from __future__ import annotations

import json
import multiprocessing as mp
import sys
import threading
import time
from pathlib import Path

import pytest

from danus.core import GlobalMemory
from danus.core import _util
from danus.core._util import append_jsonl, read_jsonl, read_jsonl_report


def _write_bytes(path: Path, *chunks: bytes) -> None:
    path.write_bytes(b"".join(chunks))


# ---- A: reads never block on a torn line -----------------------------------------

def test_read_skips_non_utf8_and_torn_lines_and_counts_them(tmp_path):
    good1 = json.dumps({"id": "a", "v": "σ₃"}, ensure_ascii=False).encode()
    good2 = json.dumps({"id": "b"}).encode()
    f = tmp_path / "x.jsonl"
    # a line starting mid multibyte character (the real failure), a JSON tail, a non-object
    _write_bytes(f, good1, b"\n", b"\x83(2^a p)-1.\"}}\n", b'verifiable": false}\n', b"[1,2]\n", good2, b"\n\n")
    rows, skipped = read_jsonl_report(f)
    assert [r["id"] for r in rows] == ["a", "b"] and skipped == 3
    assert read_jsonl(f) == rows
    assert read_jsonl_report(tmp_path / "missing.jsonl") == ([], 0)


def test_global_memory_search_survives_bad_bytes_and_reports_them(tmp_path):
    gm = GlobalMemory(tmp_path)
    gm.append("example", claim="cube root of sigma", evidence="e", author="w")
    with open(tmp_path / "global_memory" / "example.jsonl", "ab") as h:
        h.write(b"\x83torn tail\n")
    gm.append("obstacle", claim="no cube root here", evidence="", author="w")
    res = gm.search("cube root")                       # all kinds; used to raise UnicodeDecodeError
    assert res["results_by_kind"]["example"]["count"] == 1
    assert res["skipped_malformed"] == {"example": 1}
    assert len(gm.read("example")) == 1


def test_clean_store_has_no_skipped_key(tmp_path):
    gm = GlobalMemory(tmp_path)
    gm.append("obstacle", claim="x", evidence="", author="w")
    assert "skipped_malformed" not in gm.search("x")


# ---- B: appends are serialized ---------------------------------------------------

@pytest.mark.skipif(_util.fcntl is None, reason="needs POSIX flock")
def test_append_waits_for_the_lock(tmp_path):
    import fcntl
    path = tmp_path / "m.jsonl"
    lock_path = path.with_name(path.name + ".lock")
    lock_path.touch()
    done = threading.Event()
    with open(lock_path, "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        t = threading.Thread(target=lambda: (append_jsonl(path, {"id": "late"}), done.set()), daemon=True)
        t.start()
        assert not done.wait(0.4), "append did not wait for the held lock"
        assert not path.exists() or path.read_bytes() == b""
        fcntl.flock(held, fcntl.LOCK_UN)
    assert done.wait(5)
    assert read_jsonl(path) == [{"id": "late"}]


def _hammer(args):
    path, wid, n = args
    for i in range(n):
        append_jsonl(Path(path), {"id": f"{wid}-{i}", "pad": "σ₃" * (50 + (i * 37 + wid * 11) % 600)})


def test_concurrent_appends_lose_nothing(tmp_path):
    path = tmp_path / "c.jsonl"
    procs, n = 6, 60
    with mp.get_context("fork" if sys.platform != "win32" else "spawn").Pool(procs) as pool:
        pool.map(_hammer, [(str(path), w, n) for w in range(procs)])
    rows, skipped = read_jsonl_report(path)
    assert skipped == 0 and len({r["id"] for r in rows}) == procs * n


def test_append_is_one_complete_line_even_for_large_records(tmp_path):
    path = tmp_path / "big.jsonl"
    append_jsonl(path, {"id": "big", "pad": "σ" * 300_000})
    append_jsonl(path, {"id": "after"})
    rows, skipped = read_jsonl_report(path)
    assert [r["id"] for r in rows] == ["big", "after"] and skipped == 0
