"""Offline hot-path comparison with temporary fixture data and no SSH connection."""

import argparse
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
import server
import structure
import test_index
import transport
import worker


def seed(db, count, jobs):
    indexing.ensure(db)
    parsed = structure.encode(structure.parse("a.py", b"def run(x): return x + 1"))
    with db.write() as c:
        c.executemany(
            """INSERT INTO file_index(server_id,workspace_id,relative_path,file_type,structure)
               VALUES('lab','mambair',?,'file',?)""",
            ((f"code/MambaIR/a{i:05d}.py", parsed) for i in range(count)),
        )
        c.executemany(
            """INSERT INTO file_changes(workspace_id,kind,path,created,summary)
               VALUES('mambair','MODIFIED',?,?,?)""",
            (
                (f"code/MambaIR/a{i:05d}.py", i, '[{"name":"run"}]')
                for i in range(count)
            ),
        )
        c.executemany(
            """INSERT INTO submissions(submission_id,remote_task_id,task_status,created_at)
               VALUES(?,?,'SUCCEEDED',?)""",
            ((r["job_id"], r["job_id"], i) for i, r in enumerate(jobs)),
        )


def measure(db, ssh, root, samples):
    jobs = [
        {"job_id": f"{i:032x}", "state": "finished", "returncode": 0}
        for i in range(1000)
    ]
    seed(db, 10000, jobs)
    ssh.call = lambda op, **kwargs: (
        jobs if op == "jobs" else pytest.fail("offline only")
    )
    code = "".join(
        f"def f{i}(x):\n    return print(x + {i})\n" for i in range(300)
    ).encode()
    (root / "lines.py").write_bytes(b"needle\n" * 5000)

    def bootstrap():
        sources = transport.worker_sources(ssh.profile)
        if hasattr(transport, "worker_frames"):
            return transport.worker_frames(*sources)
        return b"".join(transport.pack(data) for data in sources)

    def live_search():
        cursor = ""
        for _ in range(10):
            result = worker.live_page(
                "search", "code/MambaIR", "*.py", "needle", 500, cursor, "full"
            )
            cursor = result.get("next_cursor", "")
        assert result["total"] == 5000 and not cursor

    # Run the worker with the same in-memory policy as its real bootstrap.
    worker.POLICY = ssh.profile.project.remote_rules()
    probes = {
        "tree": lambda cur: server.workspace_tree(source="cache", cursor=cur),
        "directory": lambda cur: server.list_directory(
            "code/MambaIR", source="cache", cursor=cur
        ),
        "names": lambda cur: server.search_files(source="cache", cursor=cur),
        "symbols": lambda cur: server.search_symbols("run", source="cache", cursor=cur),
        "journal": lambda cur: server.workspace_changes(cursor=cur),
        "jobs": lambda _: server.job_list(source="live"),
        "parse": lambda _: structure.parse("suite.py", code),
        "pack": lambda _: bootstrap(),
        "live_text_10_pages": lambda _: live_search(),
    }
    first = {}
    timings = {name: [] for name in probes}
    cursors = {}
    for i in range(samples + 1):
        for name, run in probes.items():
            t = time.perf_counter()
            with ledger.request():
                result = run(cursors.get(name, ""))
            elapsed = (time.perf_counter() - t) * 1000
            if name in {"tree", "directory", "names", "symbols", "journal"}:
                assert result["total"] == 10000
                cursors[name] = result["next_cursor"]
            if i:
                timings[name].append(elapsed)
            else:
                first[name] = elapsed
    for name, values in timings.items():
        print(
            name,
            "first ms",
            round(first[name], 3),
            "median ms",
            round(statistics.median(values), 3),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=7)
    args = parser.parse_args()
    if not 1 <= args.samples <= 100:
        parser.error("samples must be 1..100")
    with tempfile.TemporaryDirectory() as tmp, pytest.MonkeyPatch.context() as patch:
        home = Path(tmp).resolve()
        with contextmanager(conftest.isolated_project.__wrapped__)(home, patch):
            measure(*test_index.tree.__wrapped__(home, patch), args.samples)
