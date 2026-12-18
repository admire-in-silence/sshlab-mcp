"""Verify paging, request isolation, worker checkpoints and history without SSH."""

import ast
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import replace

import pytest

import indexing
import ledger
import queries
import remote_files
import responses
import server
import structure
import training
import transport
import worker
from bounded import ByteCache
from test_protocol import PipeEndpoint

pytest_plugins = ["test_index"]


def populate(db, count=150):
    indexing.ensure(db)
    data = structure.encode(structure.parse("sample.py", b"def match(): return work()"))
    with db.write() as c:
        c.executemany(
            """INSERT INTO file_index(server_id,workspace_id,relative_path,file_type,structure)
               VALUES('lab','mambair',?,'file',?)""",
            ((f"code/MambaIR/p{i:03}.py", data) for i in range(count)),
        )
        c.execute("""INSERT INTO file_index(server_id,workspace_id,relative_path,file_type,structure)
               VALUES('lab','mambair','code/MambaIR/z.py','file','{"parse_error":"SyntaxError"}')""")


def test_cached_search_cross_block_rebuild_and_invalidation(tree, monkeypatch):
    db, ssh, _ = tree
    populate(db)
    args = {"query": "match", "limit": 57, "detail_level": "full", "source": "cache"}
    a = server.search_symbols(**args)
    assert a["unparsed"] == 1 and a["total"] == 150
    b = server.search_symbols(**args, cursor=a["next_cursor"])
    assert b["unparsed"] == 1 and b["hits"][0]["calls"] == ["work"]
    assert b["hits"][-1]["path"].endswith("p113.py")
    b["hits"][0]["calls"].clear()
    with monkeypatch.context() as m:
        m.setattr(indexing, "scoped_rows", lambda *a: pytest.fail("reloaded index"))
        again = server.search_symbols(**args, cursor=a["next_cursor"])
        assert again["hits"][0]["calls"] == ["work"]
    monkeypatch.setattr(queries, "_hits", ByteCache(128, 1))
    assert server.search_symbols(**args, cursor=a["next_cursor"]) == again
    with pytest.raises(ValueError, match="cursor"):
        server.search_symbols(**dict(args, query="mat"), cursor=a["next_cursor"])
    indexing.configure(db, "mambair", notify=False)
    with pytest.raises(ValueError, match="cursor"):
        server.search_symbols(**args, cursor=a["next_cursor"])
    assert not ssh.calls


def test_concurrent_cached_pages_are_isolated(tree):
    db, _, _ = tree
    populate(db)
    first = server.search_files(source="cache", limit=23)

    def read():
        r = server.search_files(source="cache", cursor=first["next_cursor"], limit=25)
        hits = r["hits"].copy()
        r["hits"].clear()
        return hits

    with ThreadPoolExecutor(4) as pool:
        rows = [pool.submit(copy_context().run, read) for _ in range(6)]
    assert all(
        f.result() == [f"code/MambaIR/p{i:03}.py" for i in range(23, 48)] for f in rows
    )


def test_other_server_cannot_reuse_hits_or_cursor(tree):
    db, ssh, _ = tree
    populate(db, 2)
    first = server.search_symbols("match", source="cache", limit=1)
    ssh.profile = replace(ssh.profile, alias="second")
    other = ledger.Ledger(profile=ssh.profile)
    populate(other, 3)
    assert server.search_symbols("match", source="cache", limit=1)["total"] == 3
    with pytest.raises(ValueError, match="cursor"):
        server.search_symbols("match", source="cache", cursor=first["next_cursor"])


def test_depth_literal_root_and_detail_timestamps(tree):
    db, ssh, root = tree
    for folder in ("u_%", "u_a", "子目录"):
        p = root / folder
        p.mkdir()
        (p / "child.py").write_text("pass")
    assert indexing.refresh(db, ssh, "mambair")["complete"]
    base = "code/MambaIR"
    names = [base + "/", base + "/u_%/", base + "/u_a/", base + "/子目录/"]
    assert server.workspace_tree(depth=1, source="cache")["entries"] == names
    assert server.workspace_tree(path=base + "/u_%", source="cache")["entries"] == [
        base + "/u_%/",
        base + "/u_%/child.py",
    ]
    assert server.list_directory(base, source="cache")["entries"] == [
        {"name": f, "type": "dir"} for f in ("u_%", "u_a", "子目录")
    ]
    args = {"source": "cache", "detail_level": "detail", "limit": 1}
    a = server.workspace_tree(**args)
    assert a["entries"][0]["relative_path"] == base
    compact = server.workspace_tree(source="cache", limit=1)
    server.read_file(base + "/u_a/child.py")
    with pytest.raises(ValueError, match="cursor"):
        server.workspace_tree(**args, cursor=a["next_cursor"])
    assert (
        server.workspace_tree(source="cache", cursor=compact["next_cursor"])["total"]
        == 7
    )


def test_sql_window_limits_and_order(tree):
    db, ssh, _ = tree
    populate(db)
    with ledger.request():
        handle = ledger.for_profile(ssh.profile)
        calls = []
        with handle.db() as c:
            c.set_trace_callback(calls.append)
        a = server.workspace_tree(source="cache", limit=5)
        b = server.workspace_tree(source="cache", limit=7, cursor=a["next_cursor"])
    assert b["entries"][0].endswith("p005.py")
    reads = [s for s in calls if " FROM file_index " in s and "count(*)" not in s]
    assert len(reads) == 2 and "LIMIT 7 OFFSET 5" in reads[1]
    assert not any("structure" in s for s in reads)
    with pytest.raises(ValueError, match="cursor"):
        server.workspace_tree(depth=3, source="cache", cursor=a["next_cursor"])
    with pytest.raises(ValueError, match="limit"):
        server.workspace_tree(limit=501, source="cache")


def test_changes_pruning_filters_and_addition(tree):
    db, _, _ = tree
    indexing.ensure(db)
    with db.write() as c:
        c.executemany(
            """INSERT INTO file_changes(workspace_id,created,path,kind,summary)
                        VALUES(?,?,?,'MODIFIED','[{"name":"函数"}]')""",
            [("mambair", i, f"{i}.py") for i in range(8)]
            + [("scripts", 9, "extra.py")],
        )

    def get(**kw):
        return server.workspace_changes("mambair", after=1, since=2, limit=2, **kw)

    a = get()
    assert a["total"] == 6 and "summary" not in a["changes"][0]
    assert [r["seq"] for r in get(cursor=a["next_cursor"])["changes"]] == [6, 5]
    assert get(detail_level="detail")["changes"][0]["summary"] == [{"name": "函数"}]
    with db.write() as c:
        c.execute("DELETE FROM file_changes WHERE seq<=3")
    with pytest.raises(ValueError, match="cursor"):
        get(cursor=a["next_cursor"])
    b = get()
    with db.write() as c:
        c.execute("INSERT INTO file_changes(workspace_id,created) VALUES('mambair',10)")
    with pytest.raises(ValueError, match="cursor"):
        get(cursor=b["next_cursor"])


def test_bounded_storage_and_nested_parse_results(monkeypatch):
    cache = ByteCache(180, 2)
    cache.put(1, b"x")
    cache.put(2, b"y")
    cache.get(1)
    cache.put(3, b"z")
    cache.put(4, b"z" * 300)
    assert cache.get(1) == b"x" and cache.get(2) is cache.get(4) is None
    monkeypatch.setattr(structure, "_parsed", ByteCache(1024**2, 16))
    data = b"class C:\n @tag(z())\n def f(self,x=arg()):\n  def g(): return inner()\n  return outer(g())\n"
    a = structure.parse("demo.py", data)
    expected = [
        sorted({ast.unparse(t.func) for t in ast.walk(n) if isinstance(t, ast.Call)})
        for n in ast.walk(ast.parse(data))
        if isinstance(n, (ast.ClassDef, ast.FunctionDef))
    ]
    assert [i["calls"] for i in a["symbols"]] == expected
    a["symbols"][0]["calls"].clear()
    with monkeypatch.context() as m:
        m.setattr(structure, "python", lambda *a: pytest.fail("reparsed"))
        assert structure.parse("other.PY", data)["symbols"][0]["calls"] == expected[0]
    assert "symbols" not in structure.parse("demo.yaml", data)
    assert "parse_error" in structure.parse("bad.py", b"syntax error")
    assert structure.parse("demo.py", data.replace(b"inner", b"other"))["symbols"][-1][
        "calls"
    ] == ["other"]
    cfg = b"password: secret\nlr: 0.1"
    one = structure.parse("a.yaml", cfg)
    one["fields"].clear()
    fields = structure.parse("a.yaml", cfg)["fields"]
    assert [r["key"] for r in fields] == ["lr"]


def test_bootstrap_cache_exact_bytes_and_policy(tree, monkeypatch, tmp_path):
    _, ssh, _ = tree
    p = tmp_path / "helper.py"
    p.write_bytes(b"version=1")
    monkeypatch.setattr(transport, "SOURCE", p)
    transport.worker_frames.cache_clear()

    def frames():
        return transport.worker_frames(*transport.worker_sources(ssh.profile))

    a = frames()
    assert frames() == a and transport.worker_frames.cache_info().hits == 1
    stamp = p.stat()
    p.write_bytes(b"version=2")
    os.utime(p, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    b = frames()
    assert b != a
    ssh.profile = replace(ssh.profile, alias="different")
    assert frames() != b
    assert ssh.profile.jobs.encode() in transport.worker_sources(ssh.profile)[0]


def test_live_history_only_writes_changes(tree, monkeypatch):
    db, ssh, _ = tree
    jobs = [
        {"job_id": f"{i:032x}", "state": "finished", "returncode": 0}
        for i in range(1000)
    ]
    key = jobs[0]["job_id"]
    with db.write() as c:
        c.executemany(
            """INSERT INTO submissions(submission_id,remote_task_id,task_status)
                        VALUES(?,?,'SUCCEEDED')""",
            [(j["job_id"], j["job_id"]) for j in jobs],
        )
        c.execute(
            "UPDATE submissions SET task_status='RUNNING' WHERE remote_task_id=?",
            (key,),
        )
        c.execute(
            "INSERT INTO experiments(experiment_id,training_task_id,experiment_status) VALUES('a',?,'RUNNING')",
            (key,),
        )
        c.execute(
            "INSERT INTO submissions(submission_id,remote_task_id,task_status) VALUES('b',?,'REUSED')",
            (key,),
        )
    ssh.call = lambda op, **kw: jobs
    calls = []
    observe = training.observe

    def track(c, job):
        calls.append(job["job_id"])
        observe(c, job)

    monkeypatch.setattr(training, "observe", track)
    assert server.job_list()["total"] == 1000 and calls == [key]
    with db.db() as c:
        assert (
            c.execute("SELECT state FROM training_events").fetchall()[0][0]
            == "SUCCEEDED"
        )
        assert c.execute("SELECT completed_at FROM experiments").fetchone()[0]
        assert (
            c.execute(
                "SELECT task_status FROM submissions WHERE submission_id='b'"
            ).fetchone()[0]
            == "REUSED"
        )
    monkeypatch.setattr(
        ledger.Ledger, "write", lambda _: pytest.fail("unexpected write")
    )
    jobs[1]["returncode"] = 1
    assert server.job_list()["result"][1]["returncode"] == 1
    assert calls == [key]


def test_history_compact_keeps_live_receipts(tree):
    _, _, _root = tree
    key = "e" * 32
    folder = worker.job_dir(key)
    folder.mkdir(parents=True)
    (folder / "job.json").write_text(
        json.dumps(
            {
                "job_id": key,
                "pid": 0,
                "ticks": None,
                "command": ["training"],
                "signature": "sig",
            }
        )
    )
    exit_file = folder / "exit.json"
    exit_file.write_text('{"returncode":0}')
    full = worker.dispatch("jobs")[0]
    compact = worker.dispatch("jobs", compact=True)[0]
    assert compact == responses.compact_job(full)
    assert "command" in full and "command" not in compact
    exit_file.write_text('{"returncode":2}')
    assert worker.dispatch("jobs", compact=True)[0]["returncode"] == 2
    exit_file.write_text("bad")
    assert worker.dispatch("jobs", compact=True)[0]["state"] == "unknown"
    exit_file.unlink()
    assert worker.dispatch("jobs", compact=True)[0]["state"] == "unknown"


def test_text_cursor_skips_reencoding_but_rechecks_prior_files(tree, monkeypatch):
    _, _, root = tree
    (root / "a.py").write_bytes(b"hit a\n")
    (root / "b.py").write_bytes(b"hit b\n" * 600)

    def fetch(cursor=""):
        return worker.live_page(
            "search", "code/MambaIR", "*.py", "hit", 200, cursor, "full"
        )

    cur = fetch()["next_cursor"]
    encode = json.dumps
    seen = []

    def track(item, **kw):
        if isinstance(item, dict) and "line" in item:
            seen.append(item["line"])
        return encode(item, **kw)

    monkeypatch.setattr(worker.json, "dumps", track)
    second = fetch(cur)
    assert second["hits"][0]["line"] == 200
    assert len(seen) <= 202
    worker._text_checkpoints.clear()
    assert fetch(cur) == second
    (root / "a.py").write_bytes(b"hit c\n")
    with pytest.raises(ValueError, match="changed"):
        fetch(second["next_cursor"])


def test_live_page_after_pipe_restart(tmp_path):
    root = tmp_path / "worker"
    root.mkdir()
    file = root / "test.py"
    file.write_bytes(b"hit 1\nhit 2\nhit 3\n")
    ssh = PipeEndpoint(root)
    args = {"path": ".", "pattern": "*.py", "needle": "hit", "limit": 1}
    try:
        cur = ssh.call("search", **args)["next_cursor"]
        second = ssh.call("search", cursor=cur, **args)
        ssh.close()
        assert ssh.call("search", cursor=cur, **args) == second
        old = file.stat()
        file.write_bytes(b"hit 4\nhit 2\nhit 3\n")
        os.utime(file, ns=(old.st_atime_ns, old.st_mtime_ns))
        with pytest.raises(ValueError, match="changed"):
            ssh.call("search", cursor=second["next_cursor"], **args)
    finally:
        ssh.close()


def test_scan_page_reuses_parent_and_closes_handles(tree, monkeypatch):
    _, ssh, root = tree
    for i in range(15):
        folder = root / str(i)
        folder.mkdir()
        (folder / "file.py").write_text("pass")
    opened = []
    original = os.scandir

    def track(path):
        stream = original(path)
        opened.append((path, stream))
        return stream

    monkeypatch.setattr(
        remote_files, "POLICY", ssh.profile.project.remote_rules(), raising=False
    )
    monkeypatch.setattr(remote_files.os, "scandir", track)
    key = "code/MambaIR"

    def scan(stack, limit):
        return remote_files.scan(
            worker.safe,
            worker.read_small,
            key,
            "code",
            indexing.settings({}, "code"),
            stack,
            limit,
            20,
        )

    first = scan([[key, 0, -1, None]], 18)
    assert first["stack"]
    assert len([p for p, _ in opened if p == root]) == 1
    assert all(next(stream, None) is None for _, stream in opened)
    rest = scan(json.loads(json.dumps(first["stack"])), 40)
    assert not rest["stack"]
    assert len({r[0] for r in first["rows"] + rest["rows"]}) == 31
    assert len([p for p, _ in opened if p == root]) == 2
    first["stack"][0][4] = "0" * 64
    assert scan(first["stack"], 40) == {"unstable": key}
    assert all(next(stream, None) is None for _, stream in opened)


def test_scan_aborts_on_parent_change(tree, monkeypatch):
    _, _, root = tree
    (root / "branch").mkdir()
    (root / "branch" / "demo.py").touch()
    old = remote_files.describe

    def observe(path, name):
        row = old(path, name)
        if name.endswith("demo.py"):
            (root / "added.py").touch()
            os.utime(root, (1000, 1000))
        return row

    monkeypatch.setattr(remote_files, "describe", observe)
    key = "code/MambaIR"
    result = remote_files.scan(
        worker.safe,
        worker.read_small,
        key,
        "code",
        indexing.settings({}, "code"),
        [[key, 0, -1, None]],
        40,
        20,
    )
    assert result == {"unstable": key}


def test_config_block_budget_and_filename_pattern_equivalence(tree, monkeypatch):
    from pathlib import PurePosixPath

    db, _, _ = tree
    indexing.ensure(db)
    entries = [
        "code/MambaIR/" + n for n in ("a.py", "b.PY", "sub/c.py", "d.中文", "e.cfg")
    ]
    with db.write() as c:
        data = {
            "fields": [
                {"key": f"lr.{i}", "value": "x" * 400, "line": i} for i in range(77)
            ]
        }
        c.executemany(
            "INSERT INTO file_index(server_id,workspace_id,relative_path,file_type,structure) VALUES('lab','mambair',?,'file',?)",
            [
                (name, structure.encode(data) if name.endswith(".cfg") else None)
                for name in entries
            ],
        )
    for pattern in ("*.py", "[ab].*", "*", "sub/*.py", "?.中文", "?.PY"):
        result = server.search_files(pattern=pattern, source="cache")
        assert result["hits"] == sorted(
            n for n in entries if PurePosixPath(n).match(pattern)
        )
    a = server.search_config("lr", source="cache", limit=500)
    assert len(a["hits"]) < 15 and a["total"] == 77
    b = server.search_config("lr", source="cache", cursor=a["next_cursor"])
    assert b["hits"][0]["line"] == len(a["hits"])
    monkeypatch.setattr(queries, "_hits", ByteCache(16, 1))
    assert server.search_config("lr", source="cache", cursor=a["next_cursor"]) == b
    with pytest.raises(ValueError, match="cursor"):
        server.search_config(
            "lr", source="cache", cursor=a["next_cursor"].split(".")[0] + ".200"
        )


def test_history_running_state_and_experiment_recovery(tree, monkeypatch):
    db, _, _ = tree
    key = "b" * 32
    with db.write() as c:
        c.execute(
            "INSERT INTO submissions(submission_id,remote_task_id,task_status,updated_at) VALUES(?,?,'RUNNING',1)",
            (key, key),
        )
        c.execute(
            "INSERT INTO experiments(experiment_id,training_task_id,experiment_status) VALUES('a',?,'UNKNOWN')",
            (key,),
        )
    job = {"job_id": key, "state": "running"}
    training.reconcile(db, [job])
    with db.db() as c:
        assert (
            c.execute("SELECT experiment_status FROM experiments").fetchone()[0]
            == "RUNNING"
        )
        assert not c.execute("SELECT * FROM training_events").fetchone()
    monkeypatch.setattr(db, "write", lambda: pytest.fail("unexpected write"))
    training.reconcile(db, [job])
    training.reconcile(db, [])
