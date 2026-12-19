"""Incremental work must preserve observations, permissions and resumable cursors."""

import json
import os
from collections import OrderedDict

import pytest

import background
import indexing
import ledger
import profiles
import remote_files
import schema
import server
import structure
import worker
from test_protocol import PipeEndpoint

pytest_plugins = ["test_index"]

BASE = "code/MambaIR"


@pytest.fixture
def history(tree, monkeypatch):
    monkeypatch.setattr(worker, "_HISTORY_SUPPORTED", True)
    monkeypatch.setattr(worker, "_history", OrderedDict())
    reads = []
    original = worker.read_small

    def track(path):
        reads.append((path.parent.name, path.name))
        return original(path)

    monkeypatch.setattr(worker, "read_small", track)
    folders = []
    for i in range(4):
        key = f"{i:032x}"
        folder = worker.job_dir(key)
        folder.mkdir(parents=True)
        meta = {"job_id": key, "pid": 0, "ticks": None, "command": ["x"]}
        (folder / "job.json").write_text(json.dumps(meta))
        if i < 3:
            (folder / "exit.json").write_text('{"returncode":0}')
        folders.append(folder)
    return folders, reads


def test_history_reads_only_changed_and_unresolved(history):
    folders, reads = history
    listed = worker.dispatch("jobs")
    assert len(reads) == 7 and len(worker._history) == 3
    for row in listed:
        row["command"].append("modified")
    reads.clear()
    again = worker.dispatch("jobs")
    assert reads == [(folders[3].name, "job.json")]
    assert all(r["command"] == ["x"] for r in again)
    path = folders[1] / "exit.json"
    replacement = path.with_name("tmp")
    original = path.stat()
    replacement.write_text('{"returncode":9}')
    os.utime(replacement, ns=(original.st_atime_ns, original.st_mtime_ns))
    os.replace(replacement, path)
    reads.clear()
    jobs = {j["job_id"]: j for j in worker.dispatch("jobs", compact=True)}
    assert jobs[folders[1].name]["returncode"] == 9
    assert len(reads) == 3
    assert {key for key, _ in reads} == {folders[1].name, folders[3].name}
    reads.clear()
    worker.dispatch("lookup", job_id=folders[0].name)
    worker.dispatch("status", job_id=folders[0].name, stop=True)
    assert len(reads) == 4


def test_history_legacy_runner_damage_and_recovery(history):
    folders, _ = history
    key = folders[0].name

    def first():
        return next(j for j in worker.dispatch("jobs") if j["job_id"] == key)

    assert first()["pid"] == 0
    runner = folders[0] / "runner.json"
    runner.write_text('{"pid":1,"ticks":"aa"}')
    assert first()["pid"] == 1
    runner.write_text("bad")
    assert first()["state"] == "unknown"
    runner.unlink()
    assert first()["pid"] == 0
    exit_file = folders[0] / "exit.json"
    exit_file.unlink()
    assert first()["state"] == "unknown"
    exit_file.write_text('{"returncode":false}')
    assert first()["state"] == "unknown"
    exit_file.write_text('{"returncode":-1}')
    assert first()["returncode"] == -1
    (folders[0] / "job.json").unlink()
    assert len(worker.dispatch("jobs")) == 3


def test_history_cache_limits_and_fallback(history, monkeypatch):
    folders, reads = history
    monkeypatch.setattr(worker, "_HISTORY_LIMIT", 1)
    for folder in folders[:3]:
        worker.history_job(folder.name)
    assert list(worker._history) == [folders[2]]
    key = folders[2].name
    reads.clear()
    worker.history_job(key)
    assert not reads
    monkeypatch.setattr(worker.os, "access", lambda *a: False)
    worker.history_job(key)
    assert len(reads) == 2 and not worker._history
    monkeypatch.setattr(worker, "_HISTORY_SUPPORTED", False)
    worker.history_job(key)
    assert len(reads) == 4


def test_history_during_replacement_and_timeout(history, monkeypatch):
    folders, reads = history
    folder = folders[0]
    finish = worker.finish_job

    def replace(meta, path):
        finish(meta, path)
        path.write_text('{"returncode":123}')

    monkeypatch.setattr(worker, "finish_job", replace)
    assert worker.history_job(folder.name)["returncode"] == 123
    assert folder not in worker._history
    monkeypatch.setattr(worker, "finish_job", finish)
    monkeypatch.setattr(worker, "_HISTORY_TTL", 0)
    reads.clear()
    worker.history_job(folder.name)
    worker.history_job(folder.name)
    assert len(reads) == 4


def details():
    return {
        r["relative_path"]: r
        for r in server.workspace_tree(source="cache", detail_level="full", depth=10)[
            "entries"
        ]
    }


@pytest.mark.parametrize("same_tick", [True, False])
def test_unchanged_full_scan_uses_constant_writes(tree, monkeypatch, same_tick):
    if same_tick:
        stamp = indexing.time.time()
        monkeypatch.setattr(indexing.time, "time", lambda: stamp)
    _, ssh, root = tree
    for i in range(23):
        (root / f"{i}.py").write_text("def hello():pass")
    with ledger.request():
        db = ledger.for_profile(ssh.profile)
        first = indexing.refresh(db, ssh, "mambair")
        before = details()
        with db.db() as c:
            start = c.total_changes
        ssh.calls.clear()
        second = indexing.refresh(db, ssh, "mambair")
        assert c.total_changes - start == 4
        assert second["complete"] and second["scanned"] == 24
        assert second["changes"] == 0 and ssh.calls == ["scan", "confirm"]
        assert (
            c.execute(
                "SELECT scanned_count FROM scan_state WHERE scan_id=?",
                (second["scan_id"],),
            ).fetchone()[0]
            == 24
        )
        assert c.execute("SELECT count(*) FROM staging").fetchone()[0] == 0
    assert first["scan_id"] != second["scan_id"]
    after = details()
    for path, entry in after.items():
        assert entry["last_seen_scan_id"] == second["scan_id"]
        assert entry["last_seen_at"] == second["verified"]
        assert entry.get("last_verified_at") == before[path].get("last_verified_at")


def test_same_tick_preserves_the_latest_scan(tree, monkeypatch):
    db, ssh, root = tree
    (root / "file.py").write_text("pass")
    name = BASE + "/file.py"
    stamp = indexing.time.time()
    monkeypatch.setattr(indexing.time, "time", lambda: stamp)
    indexing.refresh(db, ssh, "mambair")
    full = indexing.refresh(db, ssh, "mambair")
    assert details()[name]["last_seen_scan_id"] == full["scan_id"]
    partial = indexing.refresh(db, ssh, "mambair", scope=name)
    server.read_file(name)
    assert details()[name]["last_seen_scan_id"] == partial["scan_id"]
    final = indexing.refresh(db, ssh, "mambair")
    assert details()[name]["last_seen_scan_id"] == final["scan_id"]


def test_observations_survive_partial_point_and_pruning(tree):
    db, ssh, root = tree
    (root / "sub").mkdir()
    (root / "sub/inner.py").write_text("pass")
    (root / "outer.py").write_text("pass")
    inner, outer = BASE + "/sub/inner.py", BASE + "/outer.py"
    indexing.refresh(db, ssh, "mambair")
    full = indexing.refresh(db, ssh, "mambair")
    part = indexing.refresh(db, ssh, "mambair", scope=BASE + "/sub")
    assert details()[inner]["last_seen_scan_id"] == part["scan_id"]
    server.read_file(outer)
    with db.write() as c:
        c.execute("DELETE FROM scan_state")
        schema.prune(c)
    result = details()
    assert result[outer]["last_seen_scan_id"] == full["scan_id"]
    assert result[outer]["last_seen_at"] >= full["verified"]
    assert result[inner]["last_seen_scan_id"] == part["scan_id"]
    assert indexing.workspace(db, "mambair")["verified"] == full["verified"]
    assert indexing.refresh(db, ssh, "mambair", hash_small=True)["changes"] == 0
    assert details()[inner]["last_verified_at"] >= result[inner]["last_verified_at"]


def test_confirmation_failure_keeps_resumable_buffer(tree):
    db, ssh, root = tree
    for i in range(7):
        (root / f"{i}.py").touch()
    first = indexing.refresh(db, ssh, "mambair")

    def deny(op, kw):
        if op == "confirm":
            raise ConnectionError

    ssh.before = deny
    result = indexing.refresh(db, ssh, "mambair")
    assert result["status"] == "unknown" and len(result["partial"]) == 8
    assert all(
        entry["last_seen_scan_id"] == first["scan_id"] for entry in details().values()
    )
    ssh.before = None
    ssh.calls.clear()
    result = indexing.refresh(db, ssh, "mambair", cursor=result["next_cursor"])
    assert (
        result["scanned"] == 8 and result["changes"] == 1 and ssh.calls == ["confirm"]
    )

    assert [event["kind"] for event in indexing.changes(db)] == ["UNKNOWN"]


def test_resume_subtree_loads_its_original_scope(tree):
    db, ssh, root = tree
    (root / "sub").mkdir()
    for file in ("a.py", "sub/b.py", "sub/c.py"):
        (root / file).touch()
    indexing.refresh(db, ssh, "mambair")
    indexing.configure(db, "mambair", rules={"max_files": 2})
    part = indexing.refresh(db, ssh, "mambair", scope=BASE + "/sub")
    assert not part["complete"]
    result = indexing.refresh(
        db, ssh, "mambair", scope=BASE + "/a.py", cursor=part["next_cursor"]
    )
    assert result["complete"] and result["scanned"] == 3 and result["changes"] == 0
    assert len(details()) == 5


def scan(stack, limit=80, **opts):
    return remote_files.scan(
        worker.safe,
        worker.read_small,
        BASE,
        "code",
        indexing.settings(opts, "code"),
        json.loads(json.dumps(stack)),
        limit,
        25,
    )


@pytest.fixture
def wide(tree, monkeypatch):
    _, ssh, root = tree
    monkeypatch.setattr(
        remote_files, "POLICY", ssh.profile.project.remote_rules(), raising=False
    )
    monkeypatch.setattr(remote_files, "_windows", OrderedDict())
    for i in range(177):
        (root / f"{i}.py").touch()
    return root, [[BASE, 0, -1, None]]


def test_page_window_rechecks_children_and_closes_streams(wide, monkeypatch):
    root, stack = wide
    opened = []
    original = os.scandir

    def track(path):
        stream = original(path)
        opened.append(stream)
        return stream

    monkeypatch.setattr(os, "scandir", track)
    first = scan(stack)
    assert all(next(stream, None) is None for stream in opened)
    unseen = next(
        p
        for p in root.iterdir()
        if p.name not in {r[0].split("/")[-1] for r in first["rows"]}
    )
    unseen.write_text("changed")
    second = scan(first["stack"])
    last = scan(second["stack"])
    rows = first["rows"] + second["rows"] + last["rows"]
    assert not last["stack"] and len(rows) == len({r[0] for r in rows}) == 178
    assert next(r[2] for r in rows if r[0] == BASE + "/" + unseen.name) == 7
    assert len(opened) == 1 and not remote_files._windows


@pytest.mark.parametrize(
    "kind", ["stamp", "cursor", "eviction", "expiry", "permission"]
)
def test_directory_checkpoint_validation(wide, monkeypatch, kind):
    root, stack = wide
    first = scan(stack)
    cursor = first["stack"]
    assert len(remote_files._windows) == 1
    if kind == "stamp":
        (root / "new.py").touch()
        os.utime(root, (900, 900))
    elif kind == "cursor":
        cursor[0][4] = "a" * 64
    elif kind == "eviction":
        remote_files._windows.clear()
    elif kind == "expiry":
        next(iter(remote_files._windows.values())).expires = 0
    elif kind == "permission":
        monkeypatch.setattr(os, "access", lambda *args: False)

        def fail(path):
            raise PermissionError

        monkeypatch.setattr(os, "scandir", fail)
        with pytest.raises(PermissionError):
            scan(cursor)
        return
    second = scan(cursor)
    if kind in ("stamp", "cursor"):
        assert second == {"unstable": BASE}
    else:
        remote_files._windows.clear()
        assert scan(cursor) == second


def test_small_windows_and_budget_keep_all_names(wide, monkeypatch):
    _, stack = wide
    monkeypatch.setattr(remote_files, "_WINDOW_BYTES", 192)
    names = []
    while stack:
        result = scan(stack, max_response_size=1024, max_directory_entries=14)
        assert result["seen"] <= 14
        for window in remote_files._windows.values():
            assert sum(remote_files.sys.getsizeof(n) + 16 for n in window.names) <= 192
        names.extend(r[0] for r in result["rows"])
        stack = result["stack"]
    assert len(names) == len(set(names)) == 178


def test_pipe_replays_checkpoint_after_restart(wide):
    _, stack = wide
    pipe = PipeEndpoint(worker.BASE)
    args = {
        "root": BASE,
        "policy": "code",
        "rules": indexing.settings({}, "code"),
        "limit": 80,
        "seconds": 20,
    }
    try:
        first = pipe.call("scan", stack=stack, **args)
        second = pipe.call("scan", stack=first["stack"], **args)
        pipe.close()
        assert pipe.call("scan", stack=first["stack"], **args) == second
    finally:
        pipe.close()


def test_startup_reuses_recovery_connection(tree, monkeypatch):
    db, ssh, _ = tree
    original = schema.connection
    opened = []

    def track(path):
        opened.append(path)
        return original(path)

    monkeypatch.setattr(profiles, "load", lambda: ("lab", {"lab": ssh.profile}))
    monkeypatch.setattr(schema, "connection", track)
    background.recover()
    assert opened == [db.path]


def test_yaml_errors_still_reported():
    assert "parse_error" in structure.parse("demo.yml", b"x: [bad")
    assert structure.parse("good.yml", b"key: ok")["fields"][0]["value"] == "ok"
