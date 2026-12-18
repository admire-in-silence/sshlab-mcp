"""Registration-only index scopes use the same atomic scan protocol as source trees."""

import pytest

import indexing
import server
import worker

pytest_plugins = ["test_index"]


def register(db, ssh, name):
    file = worker.BASE / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"contents")
    item = ssh.call("inspect", paths=[name], include_content=False)[name]
    indexing.point(db, item, "transfer", True)
    return file


def test_settings_not_reenabled(tree):
    db, ssh, src = tree
    (src / "test.py").touch()
    assert indexing.refresh(db, ssh, "mambair")["complete"]
    server.workspace_configure("mambair", enabled=False, notify=False)
    result = server.workspace_configure("mambair", rules={"max_files": 2})
    assert not result["enabled"] and not result["notify"] and result["entries"] == 2
    with pytest.raises(ValueError):
        server.workspace_refresh("mambair")
    assert not server.workspace_configure("mambair", enabled=True)["notify"]
    assert server.workspace_configure("mambair", reset_index=True)["entries"] == 0


def test_managed_scans_are_bounded_and_atomic(tree):
    db, ssh, _src = tree
    indexing.configure(db, "uploads", rules={"max_files": 2, "exclude": ["*.zip"]})
    files = [register(db, ssh, "uploads/" + str(i) + ".pth") for i in range(5)]
    register(db, ssh, "uploads/skip.zip")
    assert indexing.workspace(db, "uploads")["entries"] == 5
    register(db, ssh, "runs/independent.pth")
    files[0].unlink()
    assert not any(r["kind"] == "DELETED" for r in indexing.changes(db))
    a = indexing.refresh(db, ssh, "uploads")
    assert a["status"] == "partial" and a["scanned"] == 2

    def fail(op, kw):
        if op == "tracked":
            raise PermissionError("no read")

    ssh.before = fail
    b = indexing.refresh(db, ssh, "uploads", cursor=a["next_cursor"])
    assert b["status"] == "unknown" and not b["complete"]
    assert indexing.workspace(db, "uploads")["entries"] == 5
    ssh.before = None
    c = indexing.refresh(db, ssh, "uploads", cursor=b["next_cursor"])
    assert not c["complete"] and c["scanned"] == 2
    d = indexing.refresh(db, ssh, "uploads", cursor=c["next_cursor"])
    assert d["complete"] and d["scanned"] == 5
    assert indexing.workspace(db, "uploads")["entries"] == 4
    assert indexing.workspace(db, "runs")["entries"] == 1
    assert not any(r["path"].endswith("zip") for r in indexing.changes(db))
    with pytest.raises(ValueError, match="Expired"):
        indexing.refresh(db, ssh, "uploads", cursor=a["next_cursor"])


def test_missing_registered_path_reappears(tree):
    db, ssh, _src = tree
    indexing.configure(db, "uploads", rules={"max_directory_entries": 1})
    a = register(db, ssh, "uploads/a.zip")
    register(db, ssh, "uploads/b.zip")
    first = indexing.refresh(db, ssh, "uploads")
    r = indexing.refresh(db, ssh, "uploads", cursor=first["next_cursor"])
    assert r["complete"]
    a.unlink()
    r = indexing.refresh(db, ssh, "uploads")
    assert not r["complete"]
    a.write_bytes(b"new")
    result = indexing.refresh(db, ssh, "uploads", cursor=r["next_cursor"])
    assert not result["complete"] and result["status"] == "unstable"
    assert indexing.workspace(db, "uploads")["entries"] == 2 and not any(
        c["kind"] == "DELETED" for c in indexing.changes(db)
    )
    a.unlink()
    for _ in range(2):
        result = indexing.refresh(db, ssh, "uploads", cursor=result["next_cursor"])
    assert result["complete"] and indexing.changes(db)[0]["kind"] == "DELETED"


def test_registered_subtree_only(tree):
    db, ssh, _src = tree
    a = register(db, ssh, "runs/one/model.pth")
    b = register(db, ssh, "runs/two/model.pth")
    assert indexing.refresh(db, ssh, "runs")["complete"]
    a.unlink()
    b.unlink()
    r = indexing.refresh(db, ssh, "runs", scope="runs/one")
    assert r["complete"] and r["scanned"] == 1
    assert indexing.workspace(db, "runs")["entries"] == 1
    assert indexing.changes(db)[0]["path"] == "runs/one/model.pth"
    assert indexing.refresh(db, ssh, "runs")["changes"] == 1


def test_managed_respects_policy_after_rebuild(tree):
    db, ssh, _src = tree
    for i in range(3):
        path = f"uploads/a{i}.zip"
        register(db, ssh, path)
        k = f"{i:032x}"
        db.enqueue(
            k,
            "transfer",
            {"direction": "push", "remote_path": path, "source": [0, 0, 8]},
        )
        db.record(k, "complete", {"bytes": 8}, finish=True)
    indexing.configure(db, "uploads", rules={"include": ["*1.zip"]}, reset=True)
    assert indexing.refresh(db, ssh, "uploads")["scanned"] == 1
    assert server.workspace_tree("uploads", source="cache")["entries"] == [
        "uploads/a1.zip"
    ]
    assert len(db.rows("transfer")) == 3
    ssh.calls.clear()
    assert (
        server.search_files("uploads", "*.zip", source="cache")["hits"]
        == ["uploads/a1.zip"]
        and not ssh.calls
    )
