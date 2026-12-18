"""Offline costs of terminal history, repeated index publication and directory paging."""

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

import conftest
import indexing
import ledger
import remote_files
import test_index
import worker

BASE = "code/MambaIR"


def sample(label, samples, probe):
    times = []
    for index in range(samples + 1):
        start = time.perf_counter()
        counters = probe()
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        if index:
            times.append(elapsed)
        else:
            print(label, "first ms", elapsed, counters)
    print(label, "median ms", statistics.median(times), counters)


def history(samples):
    for i in range(100):
        key = f"{i:032x}"
        folder = worker.job_dir(key)
        folder.mkdir(parents=True)
        (folder / "job.json").write_text(
            json.dumps({"job_id": key, "pid": 1, "ticks": "1"})
        )
        (folder / "exit.json").write_text('{"returncode":0}')

    reads = 0
    original = worker.read_small

    def track(path):
        nonlocal reads
        reads += 1
        return original(path)

    def probe():
        nonlocal reads
        reads = 0
        jobs = worker.dispatch("jobs", compact=True)
        assert len(jobs) == 100 and all(j["state"] == "finished" for j in jobs)
        return {"reads": reads}

    with pytest.MonkeyPatch.context() as patch:
        # Exercise Linux caching on immutable Windows fixtures only.
        patch.setattr(worker, "_HISTORY_SUPPORTED", True, raising=False)
        patch.setattr(worker, "read_small", track)
        sample("history", samples, probe)


def refresh(ssh, samples):
    rows = [[BASE, "dir", 0, 1, 1, "1", "0", 1]] + [
        [f"{BASE}/{i}.py", "file", 10, 1, 1, "1", str(i), 1] for i in range(1, 10000)
    ]
    confirmed = 0

    def remote(op, **kw):
        nonlocal confirmed
        if op == "confirm":
            confirmed += len(kw["rows"])
            return {"stable": True}
        assert op == "scan"
        start = max(0, kw["stack"][0][2])
        end = start + kw["limit"]
        stack = [] if end >= len(rows) else [[BASE, 0, end, None]]
        return {"rows": rows[start:end], "stack": stack, "seen": len(rows[start:end])}

    ssh.call = remote
    indexing.configure(
        ledger.Ledger(profile=ssh.profile),
        "mambair",
        rules={"hash_small": False, "max_files": 20000, "max_directory_entries": 20000},
    )

    def probe():
        nonlocal confirmed
        confirmed = 0
        with ledger.request():
            db = ledger.for_profile(ssh.profile)
            with db.db() as c:
                initial = c.total_changes
            result = indexing.refresh(db, ssh, "mambair")
            assert result["complete"] and result["scanned"] == confirmed == len(rows)
            assert not result["changes"]
            return {"sqlite_changes": c.total_changes - initial, "confirmed": confirmed}

    sample("refresh", samples, probe)


def directory(root, samples):
    # Real directory and worker. Hidden names isolate enumeration from child stats.
    for i in range(2048):
        (root / f".hidden{i:04d}").touch()
    for i in range(512):
        (root / f"item{i:04d}.py").touch()
    opened = 0
    original = os.scandir

    def track(path):
        nonlocal opened
        if path == root:
            opened += 1
        return original(path)

    def probe():
        nonlocal opened
        opened = pages = 0
        stack = [[BASE, 0, -1, None]]
        entries = []
        while stack:
            data = remote_files.scan(
                worker.safe,
                worker.read_small,
                BASE,
                "code",
                indexing.settings({}, "code"),
                stack,
                32,
                25,
            )
            stack = data["stack"]
            entries.extend(row[0] for row in data["rows"])
            pages += 1
        assert len(entries) == len(set(entries)) == 513
        return {"opens": opened, "pages": pages}

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "scandir", track)
        sample("directory", samples, probe)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.samples <= 100:
        parser.error("samples must be 1..100")
    with tempfile.TemporaryDirectory() as tmp, pytest.MonkeyPatch.context() as patch:
        home = Path(tmp).resolve()
        with contextmanager(conftest.isolated_project.__wrapped__)(home, patch):
            db, ssh, root = test_index.tree.__wrapped__(home, patch)
            patch.setattr(
                remote_files,
                "POLICY",
                ssh.profile.project.remote_rules(),
                raising=False,
            )
            history(args.samples)
            refresh(ssh, args.samples)
            directory(root, args.samples)
