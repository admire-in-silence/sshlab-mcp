"""Performance invariants use offline fixtures, not timing thresholds."""

import asyncio
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

import background
import indexing
import ledger
import profiles
import projects
import schema
import server
import structure
import watch

pytest_plugins = ["test_index"]


def replace_same_stamp(path, old, new):
    before = path.stat()
    original = path.read_bytes()
    assert old in original and len(old) == len(new)
    path.write_bytes(original.replace(old, new))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_mtime_ns == before.st_mtime_ns


def test_same_stamp_tightening(isolated_project):
    profiles.CONFIG.write_text(
        'active_server="lab"\n[servers.lab]\nhost="example.invalid"\n'
        'username="test"\nport=22\npermissions=["UPLOAD"]\n'
    )
    profile = profiles.select()
    profile.require("UPLOAD")
    replace_same_stamp(profiles.CONFIG, b'"UPLOAD"', b'"READ"  ')
    with pytest.raises(profiles.ProfileError):
        profiles.select("lab", profile.scope).require("UPLOAD")
    projects.catalog().clear()
    assert projects.catalog()["demo"] == isolated_project
    with pytest.raises(TypeError):
        isolated_project.groups["code"] = ("a", "b")
    replace_same_stamp(projects.REGISTRY, b"/srv/demo", b"/srv/test")
    with pytest.raises(projects.ProjectError):
        profiles.select()


@pytest.mark.parametrize("name", ["workspace_status", "job_list", "transfer_status"])
def test_one_connection_no_idle_writes(tree, name, monkeypatch):
    db, ssh, _ = tree
    indexing.ensure(db)
    connections, statements = [], []
    original = schema.connection

    def trace(path):
        c = original(path)
        c.set_trace_callback(statements.append)
        connections.append(c)
        return c

    monkeypatch.setattr(schema, "connection", trace)
    monkeypatch.setattr(
        schema, "writer", lambda _: pytest.fail("cache read queued behind a writer")
    )
    args = {"project_id": "demo", "server_id": ssh.profile.alias}
    if name != "transfer_status":
        args["source"] = "cache"
    asyncio.run(server.mcp.call_tool(name, args))
    assert len(connections) == 1
    assert not any(
        sql.startswith(("BEGIN IMMEDIATE", "INSERT", "UPDATE", "DELETE"))
        for sql in statements
    )
    with pytest.raises(sqlite3.ProgrammingError):
        connections[0].execute("SELECT 1")


def test_request_scope_rollback_and_reopen(tree):
    _, ssh, _ = tree
    with ledger.request():
        db = ledger.for_profile(ssh.profile)
        assert db is ledger.for_profile(profiles.select())
        with pytest.raises(ValueError), db.write() as c:
            c.execute("INSERT INTO settings VALUES('temporary','x')")
            raise ValueError()
        with db.db() as reopened:
            assert c is reopened
            assert not c.execute(
                "SELECT 1 FROM settings WHERE key='temporary'"
            ).fetchone()
    with ledger.request():
        assert db is not ledger.for_profile(ssh.profile)


def test_index_upgrade_and_concurrent_alerts(tmp_path, monkeypatch):
    db = ledger.Ledger(tmp_path)
    with db.write() as c:
        for index in schema.LOOKUPS:
            c.execute(f"DROP INDEX {index}")
        c.execute(
            "INSERT INTO file_changes(kind,path,notify) VALUES('ADDED','file.py',1)"
        )
    db = ledger.Ledger(tmp_path)
    with db.db() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 21
        assert schema.LOOKUPS.keys() <= {
            row[0]
            for row in c.execute("SELECT name FROM sqlite_master WHERE type='index'")
        }
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: indexing.alerts(db, "client"), range(8)))
    assert [x["paths"] for x in results if x] == [["file.py"]]
    monkeypatch.setattr(db, "write", lambda: pytest.fail("No changes to deliver"))
    assert indexing.alerts(db, "client") is None


def test_compare_one_roundtrip_and_one_parse_per_file(tree, monkeypatch):
    db, ssh, root = tree
    (root / "a.py").write_text("x = 1")
    (root / "b.py").write_text("x = 2")
    indexing.ensure(db)
    calls = []
    parse = structure.parse

    def track(name, data):
        calls.append(name)
        return parse(name, data)

    monkeypatch.setattr(structure, "parse", track)
    names = ["code/MambaIR/a.py", "code/MambaIR/b.py"]
    assert not server.compare_files(*names)["identical"]
    assert calls == names and ssh.calls == ["inspect"]
    assert indexing.workspace(db, "mambair")["entries"] == 2


def test_bounded_inspect_retries_only_remaining_paths(tree):
    _, ssh, root = tree
    names = ["code/MambaIR/" + x for x in ("a.txt", "b.txt", "c.txt")]
    for name in names:
        (root / name.split("/")[-1]).write_bytes(b"z" * (1600 * 1024))
    batches = []
    ssh.before = lambda op, kw: batches.append(kw["paths"])
    assert [name for name, _ in indexing.inspect_many(ssh, names + names)] == names
    assert batches == [names, names[1:], names[2:]]
    assert [
        name
        for name, _ in indexing.inspect_many(
            ssh, ["missing.txt", names[0]], optional=True
        )
    ] == names[:1]
    ssh.call = lambda *args, **kw: {}
    with pytest.raises(ValueError, match="Invalid inspect"):
        list(indexing.inspect_many(ssh, names))


def test_scoped_names_are_literal_and_lightweight(tree):
    db, ssh, root = tree
    for name in ("x_a", "xxa", "x_a2"):
        (root / name).mkdir()
        (root / name / "text.py").write_text("x = 1")
    assert indexing.refresh(db, ssh, "mambair")["complete"]
    with db.db() as c:
        rows = list(indexing.scoped_rows(c, "mambair", "code/MambaIR/x_a", "names"))
    assert [r[0] for r in rows] == ["code/MambaIR/x_a", "code/MambaIR/x_a/text.py"]
    assert all(r.keys() == ["relative_path", "file_type"] for r in rows)


def test_planned_wait_is_not_sleep_recovery(tmp_path, monkeypatch):
    db = ledger.Ledger(tmp_path)
    key = "a" * 32
    watch.watch(db, key)
    db.record(key, "running", {}, delay=65)
    clock = [background.time.time()]
    monkeypatch.setattr(background.time, "time", lambda: clock[0])
    waits = []

    def advance(delay):
        waits.append(delay)
        clock[0] += delay

    monkeypatch.setattr(
        background, "process", lambda db, ssh, row: db.suspend(key, "watch")
    )
    background.consume(db, "watch", SimpleNamespace(), wait=advance)
    assert waits == pytest.approx([30, 30, 5], abs=0.5)


@pytest.mark.skipif(os.name != "nt", reason="Windows queue event")
def test_queue_wake_before_wait_and_reset(tmp_path):
    import win32event

    db = ledger.Ledger(tmp_path)
    watch.watch(db, "a" * 32)
    with (
        background.exclusive(db, "watch") as acquired,
        background.wake_signal(db, "watch") as wait,
    ):
        assert acquired and wait
        background.wake(db, "transfer")
        assert wait(0.01) == win32event.WAIT_TIMEOUT
        assert background.ensure(db, "watch")
        assert wait(0.1) == win32event.WAIT_OBJECT_0
        assert wait(0.01) == win32event.WAIT_TIMEOUT
        # The consumer and MCP producer normally run in different processes.
        subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                (
                    "import background, ledger, sys; from pathlib import Path; "
                    "assert background.ensure(ledger.Ledger(Path(sys.argv[1])), 'watch')"
                ),
                str(tmp_path),
            ],
            cwd=Path(__file__).resolve().parents[1] / "src",
            check=True,
            timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        assert wait(0.1) == win32event.WAIT_OBJECT_0
