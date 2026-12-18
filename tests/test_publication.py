"""Local endpoints only. Never transfer or replace existing server files."""

import hashlib

import pytest

import bulk
import transfers
from test_bulk import example

pytest_plugins = ["test_bulk"]


@pytest.mark.parametrize("direction", ["push", "pull"])
def test_publication_reply_lost(setup, direction, monkeypatch):
    db, ssh, local, _remote = setup
    row, source, dest, args = example(setup, direction, size=120)
    handle = bulk.Files.handle

    def lost(self, action, *a, **kw):
        result = handle(self, action, *a, **kw)
        if action == "publish":
            raise ConnectionError("lost")
        return result

    monkeypatch.setattr(bulk.Files, "handle", lost)
    with pytest.raises(ConnectionError):
        transfers.run(db, ssh, row, local)
    assert db.get(row["id"])["state"] == "publishing"
    assert dest.read_bytes() == source.read_bytes()
    transfers.run(db, ssh, db.get(row["id"]), local)
    assert db.get(row["id"])["state"] == "complete"
    assert transfers.verify(db, ssh, row["id"], local)["verified"]
    preview = transfers.preview(ssh, **args)
    assert (
        preview["action"] == "exists"
        and preview["identical"]
        and preview["source_sha256"] == preview["target_sha256"]
    )


def test_controlled_replace_and_target_change(setup):
    db, ssh, local, _remote = setup
    _row, source, dest, args = example(setup, size=64)
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"a" * 64)
    ordinary = transfers.preview(ssh, **args)
    assert not ordinary["identical"] and ordinary["warning"]
    initial = transfers.preview(ssh, replace=True, **args)
    assert initial["action"] == "replace"
    dest.write_bytes(b"other")
    with pytest.raises(ValueError):
        transfers.enqueue(
            db, ssh, transfer_id=initial["transfer_id"], replace=True, **args
        )
    assert dest.read_bytes() == b"other"
    preview = transfers.preview(ssh, replace=True, **args)
    task = transfers.enqueue(
        db, ssh, transfer_id=preview["transfer_id"], replace=True, **args
    )
    transfers.run(db, ssh, task, local)
    assert dest.read_bytes() == source.read_bytes()
    assert transfers.verify(db, ssh, task["id"], local)["verified"]


def test_changed_during_publication(setup):
    db, ssh, local, _remote = setup
    row, _source, dest, _args = example(setup, size=64)

    def write_after_hash(q):
        if q["action"] == "hash" and q.get("key"):
            dest.write_bytes(b"new")

    ssh.interrupt = write_after_hash
    with pytest.raises(ValueError, match="already exists"):
        transfers.run(db, ssh, row, local)
    assert dest.read_bytes() == b"new" and bulk.fragment(dest, row["id"]).exists()


@pytest.mark.parametrize("mib", [1, 2, 4])
def test_rebuild_missing_partial_chunks(setup, mib, monkeypatch):
    db, ssh, local, _remote = setup
    monkeypatch.setattr(bulk, "HASH_STEP", 64 * bulk.BLOCK)
    row, source, dest, args = example(setup, size=mib * bulk.BLOCK + 677)
    args["chunk_mib"] = mib
    pv = transfers.preview(ssh, **args)
    row = transfers.enqueue(db, ssh, transfer_id=pv["transfer_id"], **args)
    dest.parent.mkdir(parents=True)
    partial = bulk.fragment(dest, row["id"])
    payload = source.read_bytes()
    partial.write_bytes(payload[: mib * bulk.BLOCK - 123])
    transfers.run(db, ssh, row, local)
    with db.db() as c:
        chunks = c.execute(
            "SELECT * FROM transfer_chunks WHERE transfer_id=? ORDER BY offset",
            (row["id"],),
        ).fetchall()
    assert len(chunks) == 2
    for chunk in chunks:
        start = chunk["offset"]
        assert (
            chunk["sha256"]
            == hashlib.sha256(payload[start : start + chunk["length"]]).hexdigest()
        )
    assert dest.read_bytes() == payload
