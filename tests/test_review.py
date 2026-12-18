"""Additional offline acceptance checks for index consistency and MCP authorizations."""

import json
import time
from dataclasses import replace

import pytest

import indexing
import profiles
import responses
import schema
import server
import transport
import worker

pytest_plugins = ["test_index"]


def test_auto_continues_only_full_scope(tree):
    db, ssh, root = tree
    for i in range(7):
        (root / f"source{i}.py").write_text("def f():pass")
    indexing.configure(db, "mambair", rules={"max_files": 3})
    narrow = indexing.refresh(db, ssh, "mambair", depth=1)
    first = server.search_symbols("f")
    assert first["refresh_cursor"] != narrow["next_cursor"]
    second = server.search_symbols("f")
    assert second["refresh_cursor"] == first["refresh_cursor"] and second["stale"]
    final = server.search_symbols("f")
    assert final["complete"] and final["total"] == 7 and not final["stale"]
    ssh.calls.clear()
    assert server.search_symbols("f")["total"] == 7 and not ssh.calls


def test_auto_never_treats_remote_permission_error_as_deletion(tree):
    db, ssh, root = tree
    (root / "x.py").touch()
    server.workspace_refresh()
    (root / "x.py").unlink()

    def deny(op, q):
        if op == "scan":
            raise ValueError("PermissionError: access denied")

    ssh.before = deny
    result = server.workspace_refresh()
    assert result["status"] == "unknown" and result["error"] == "PermissionError"
    assert "permissions" in result["warning"]
    assert indexing.workspace(db, "mambair")["entries"] == 2
    assert server.workspace_tree(source="cache")["stale"]


def test_unchanged_scan_reuses_structure_and_hash(tree):
    _db, ssh, root = tree
    (root / "x.py").write_text("def a():pass")
    server.workspace_refresh()
    ssh.calls.clear()
    assert server.workspace_refresh()["changes"] == 0 and "inspect" not in ssh.calls
    assert server.search_symbols("a", source="cache")["total"] == 1
    assert (
        server.workspace_refresh(hash_small=True)["changes"] == 0
        and "inspect" in ssh.calls
    )


def test_stable_read_during_paging(tree):
    db, ssh, root = tree
    for i in range(8):
        (root / f"{i}.py").write_text("x=42")
    indexing.configure(db, "mambair", rules={"max_files": 4})

    def finish():
        r = indexing.refresh(db, ssh, "mambair")
        while r.get("next_cursor"):
            r = indexing.refresh(db, ssh, "mambair", cursor=r["next_cursor"])
        assert r["complete"]

    finish()
    scan = indexing.refresh(db, ssh, "mambair")
    assert scan["next_cursor"] == indexing.workspace(db, "mambair")["resume_cursor"]
    assert "42" in server.read_file("code/MambaIR/0.py")["text"]
    assert (
        indexing.workspace(db, "mambair")["snapshot_version"]
        == scan["snapshot_version"]
    )
    assert (
        indexing.refresh(db, ssh, "mambair", cursor=scan["next_cursor"])["status"]
        == "partial"
    )


def test_single_absence_requires_confirmation(tree):
    db, ssh, root = tree
    f = root / "one.py"
    f.write_text("old=1")
    indexing.configure(db, "single", "code/MambaIR/one.py", {"single": True})
    indexing.refresh(db, ssh, "single")
    f.unlink()

    def change(op, p):
        if op == "confirm":
            f.write_text("new=2")

    ssh.before = change
    result = indexing.refresh(db, ssh, "single")
    assert not result["complete"] and result["status"] == "unstable"
    assert not any(r["kind"] == "DELETED" for r in indexing.changes(db))
    ssh.before = None
    assert indexing.refresh(db, ssh, "single", cursor=result["next_cursor"])["complete"]


def test_claim_scan_cursor(tree):
    db, ssh, root = tree
    for i in range(6):
        (root / f"{i}.py").touch()
    indexing.configure(db, "mambair", rules={"max_files": 4, "max_concurrent_scans": 2})
    first = indexing.refresh(db, ssh, "mambair")

    def try_twice(op, q):
        if op == "scan":
            ssh.before = None
            with pytest.raises(ValueError, match="already running"):
                indexing.refresh(db, ssh, "mambair", cursor=first["next_cursor"])

    ssh.before = try_twice
    assert indexing.refresh(db, ssh, "mambair", cursor=first["next_cursor"])["complete"]


def test_live_failure_does_not_present_cached_results(tree):
    _db, ssh, root = tree
    (root / "one.py").write_text("class A:pass")
    assert server.workspace_refresh()["complete"]

    def fail(op, q):
        raise ConnectionError()

    ssh.before = fail
    result = server.search_symbols("A", source="live")
    assert (
        result["source"] == "live" and result["total"] == 0 and not result["complete"]
    )
    cache = server.search_symbols("A", source="cache")
    assert cache["source"] == "cache" and cache["total"] == 1 and not cache["complete"]
    auto = server.search_symbols("A")
    assert auto["source"] == "cache" and auto["stale"] and auto["warning"]


@pytest.mark.parametrize(
    "name,params",
    [
        ("sync_apply", {}),
        ("job_start", {}),
        ("job_stop", {}),
        ("transfer_start", {"direction": "push"}),
        ("transfer_preview", {"direction": "pull"}),
    ],
)
def test_read_only(name, params):
    profile = profiles.Profile(
        "reader", "example.invalid", 22, "test", permissions=["INDEX", "READ"]
    )
    with pytest.raises(profiles.ProfileError):
        responses.authorize(profile, name, params)


def test_revoking_read_and_index(tree):
    _db, ssh, root = tree
    (root / "file.py").write_text("def clean():pass")
    (root / "opt.yml").write_text("lr: 0.01")
    assert server.workspace_refresh()["complete"]
    meta = replace(ssh.profile, permissions=("INDEX",))
    for name in (
        "read_file",
        "search_symbols",
        "search_config",
        "workspace_changes",
        "experiment_details",
    ):
        with pytest.raises(profiles.ProfileError):
            responses.authorize(meta, name, {"detail_level": "detail"})
    responses.authorize(meta, "workspace_tree", {})
    ssh.profile = meta
    ssh.calls.clear()
    (root / "opt.yml").write_text("lr: 0.02")
    assert server.workspace_refresh()["complete"] and "inspect" not in ssh.calls
    assert "summary" not in server.workspace_changes()["changes"][0]
    ssh.profile = replace(ssh.profile, permissions=("READ",))
    ssh.calls.clear()
    assert server.search_files(source="live")["total"] == 1 and ssh.calls == ["search"]
    assert server.read_file("code/MambaIR/file.py")["text"] == "def clean():pass"
    with pytest.raises(profiles.ProfileError):
        responses.authorize(ssh.profile, "workspace_tree", {})


def test_no_duplicate_content(monkeypatch):
    data = {"text": "代码内容" * 999, "has_more": True, "next_cursor": "test"}
    normal = responses.payload("read_file", data, "2025-11-25")
    assert normal.structuredContent == data and len(normal.content[0].text) < 100
    old = responses.payload("read_file", data, "2024-11-05")
    assert json.loads(old.content[0].text) == data and old.structuredContent is None
    monkeypatch.setenv("SSHLAB_MCP_TEXT_ONLY", "1")
    assert json.loads(responses.payload("read_file", data).content[0].text) == data


def test_alert_boundaries(tree):
    db, _ssh, root = tree
    assert server.workspace_refresh()["complete"]
    start = indexing.watermark(db)
    for i in range(6):
        (root / f"{i}.py").touch()
    assert server.workspace_refresh()["changes"] == 6
    assert not indexing.alerts(db, "a", start)
    summary = indexing.alerts(db, "a")
    assert len(summary["paths"]) == 3 and summary["counts"]["ADDED"] == 6
    assert not indexing.alerts(db, "a")
    assert not indexing.alerts(
        db, "b", reported=[r["seq"] for r in indexing.changes(db)]
    )
    assert indexing.alerts(db, "c")
    assert server.workspace_changes(since=time.time() + 60)["total"] == 0


def test_abandoned_scans_and_history(tree, monkeypatch):
    db, ssh, root = tree
    indexing.configure(db, "mambair", rules={"max_files": 1})
    (root / "a.py").touch()
    result = indexing.refresh(db, ssh, "mambair")
    with db.write() as c:
        c.execute(
            "UPDATE scan_state SET started_at=0 WHERE scan_id=?", (result["scan_id"],)
        )
        monkeypatch.setenv("SSHLAB_MCP_HISTORY_LIMIT", "invalid")
        schema.prune(c)
        assert c.execute("SELECT count(*) FROM staging").fetchone()[0] == 0
    assert db.integrity()


def test_strict_path_and_inclusion_rules(tree):
    db, ssh, root = tree
    for bad in ["..", "foo/../p", "a//b", "bad\x01name"]:
        with pytest.raises(ValueError):
            indexing.path(bad)
    data = root / "basicsr/data"
    data.mkdir(parents=True)
    (data / "x.py").touch()
    (data / "ok.py").touch()
    indexing.configure(
        db, "subset", "code/MambaIR/basicsr/data", rules={"include": ["ok.py"]}
    )
    assert indexing.refresh(db, ssh, "subset")["scanned"] == 2
    assert not worker.safe("code/MambaIR/nonexistent").exists()


def test_restricted_transport_checks_before_connection(tree, monkeypatch):
    _db, ssh, _root = tree
    p = replace(ssh.profile, permissions=("READ",))
    monkeypatch.setattr(profiles, "select", lambda *a: p)
    client = transport.Workspace(p)
    monkeypatch.setattr(client, "start", lambda: pytest.fail("unexpected network"))
    for name, kw in (
        ("start", {}),
        ("put", {}),
        ("scan", {}),
        ("bulk", {"write": True}),
        ("status", {"stop": True}),
    ):
        with pytest.raises(profiles.ProfileError):
            client.call(name, **kw)
