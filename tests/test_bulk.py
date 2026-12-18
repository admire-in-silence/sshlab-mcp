"""Offline file and queue tests, including abrupt disconnect after a committed chunk."""

import base64
import hashlib
import os

import pytest

import bulk
import transfers
from ledger import Ledger


class MockSSH:
    def __init__(self, root):
        self.files = bulk.Files(root, "remote")
        self.interrupt = None

    def call(self, op, **q):
        assert op == "bulk"
        response = self.files.handle(**q)
        if self.interrupt:
            self.interrupt(q)
        return response


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(bulk, "HASH_STEP", 20000)
    local = tmp_path / "本地"
    remote = tmp_path / "远端"
    local.mkdir()
    remote.mkdir()
    return Ledger(tmp_path / "queue"), MockSSH(remote), local, remote


def example(setup, direction="push", size=bulk.BLOCK + 37, sha=""):
    db, ssh, local, remote = setup
    name = "04_数据/upload_bundle/test 数据.tar"
    path = "uploads/staging/预览.tar"
    source, dest = (
        (local / name, remote / path)
        if direction == "push"
        else (remote / path, local / name)
    )
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(os.urandom(size))
    args = {
        "local_path": name,
        "remote_path": path,
        "direction": direction,
        "root": local,
        "sha256": sha,
    }
    pv = transfers.preview(ssh, **args)
    assert pv["action"] == "create" and not dest.parent.exists()
    row = transfers.enqueue(db, ssh, transfer_id=pv["transfer_id"], **args)
    return row, source, dest, args


@pytest.mark.parametrize("direction", ["push", "pull"])
@pytest.mark.parametrize("size", [0, 3, 2 * bulk.BLOCK + 53])
def test_roundtrip(setup, direction, size):
    db, ssh, local, _ = setup
    row, source, dest, args = example(setup, direction, size)
    transfers.run(db, ssh, row, local)
    current = db.get(row["id"])
    assert not current["active"] and current["state"] == "complete"
    assert (
        current["detail"]["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    )
    assert dest.read_bytes() == source.read_bytes()
    assert transfers.preview(ssh, **args)["action"] == "exists"
    assert not bulk.fragment(dest, row["id"]).exists()


@pytest.mark.parametrize("direction", ["push", "pull"])
def test_lost_reply_restart_and_resume(setup, direction):
    db, ssh, local, remote = setup
    row, source, dest, args = example(setup, direction, 2 * bulk.BLOCK + 100)

    def disconnect(q):
        if (direction == "push" and q["action"] == "append") or (
            direction == "pull" and q["action"] == "read" and q["offset"] > 0
        ):
            raise ConnectionError()

    ssh.interrupt = disconnect
    with pytest.raises(ConnectionError):
        transfers.run(db, ssh, row, local)
    part = bulk.fragment(dest, row["id"])
    assert part.stat().st_size == bulk.BLOCK and not dest.exists()
    ssh = MockSSH(remote)
    db = Ledger(db.folder)
    pv = transfers.preview(ssh, **args)
    assert pv["action"] == "resume" and pv["saved"] == bulk.BLOCK
    transfers.run(db, ssh, db.get(row["id"]), local)
    assert dest.read_bytes() == source.read_bytes()
    assert db.get(row["id"])["detail"]["resumed_from"] == bulk.BLOCK


def test_pause_and_corrupt_partial(setup):
    db, ssh, local, _ = setup
    row, _source, dest, _ = example(setup)

    def pause(q):
        if q["action"] == "append":
            db.suspend(row["id"], "transfer")

    ssh.interrupt = pause
    with pytest.raises(transfers.Paused):
        transfers.run(db, ssh, row, local)
    assert db.get(row["id"])["state"] == "paused"
    ssh.interrupt = None
    tmp = bulk.fragment(dest, row["id"])
    tmp.write_bytes(b"wrong prefix")
    row = db.enqueue(row["id"], "transfer", row["params"])
    with pytest.raises(ValueError, match="Partial checksum"):
        transfers.run(db, ssh, row, local)
    assert not dest.exists()


@pytest.mark.parametrize("mib", [1, 2, 4])
def test_automatic_size_preserves_preview_and_partial_id(setup, mib):
    db, ssh, local, _ = setup
    name = "04_数据/upload_bundle/test.tar"
    source = local / name
    source.parent.mkdir(parents=True)
    source.write_bytes(b"same source")
    args = {
        "local_path": name,
        "remote_path": "uploads/test.tar",
        "direction": "push",
        "root": local,
    }
    new = transfers.preview(ssh, db=db, chunk_mib=None, **args)
    assert new["params"]["chunk_size"] == 4 * bulk.BLOCK
    old = transfers.preview(ssh, chunk_mib=mib, **args)
    key = old["transfer_id"]
    row = transfers.enqueue(db, ssh, transfer_id=key, chunk_mib=None, **args)
    assert row["id"] == key and row["params"] == old["params"]
    db.suspend(key, "transfer")
    assert transfers.preview(ssh, db=db, chunk_mib=None, **args)["transfer_id"] == key
    with pytest.raises(ValueError, match="changed"):
        transfers.enqueue(
            db, ssh, transfer_id=key, chunk_mib=1 if mib != 1 else 2, **args
        )
    source.write_bytes(b"changed source")
    with pytest.raises(ValueError, match="changed"):
        transfers.enqueue(db, ssh, transfer_id=key, chunk_mib=None, **args)


def test_chunk_journal_batched_and_recovered(setup, monkeypatch):
    from types import SimpleNamespace

    db, ssh, local, _ = setup
    monkeypatch.setattr(bulk, "HASH_STEP", 32 * bulk.BLOCK)
    monkeypatch.setattr(transfers, "time", SimpleNamespace(monotonic=lambda: 0))
    row, source, destination, _ = example(setup, size=4 * bulk.BLOCK + 5)
    key = row["id"]
    blocks = []

    def interrupt(q):
        if q["action"] == "append":
            blocks.append(q["offset"])
            if len(blocks) == 2:
                raise ConnectionError()

    ssh.interrupt = interrupt
    with pytest.raises(ConnectionError):
        transfers.run(db, ssh, row, local)
    with db.db() as c:
        assert (
            c.execute(
                "SELECT count(*) FROM transfer_chunks WHERE transfer_id=?", (key,)
            ).fetchone()[0]
            == 0
        )
    assert bulk.fragment(destination, key).stat().st_size == 2 * bulk.BLOCK
    ssh.interrupt = None
    transfers.run(db, ssh, db.get(key), local)
    with db.db() as c:
        chunks = c.execute(
            "SELECT offset, length, sha256 FROM transfer_chunks WHERE transfer_id=? ORDER BY offset",
            (key,),
        ).fetchall()
    expected = source.read_bytes()
    assert destination.read_bytes() == expected
    assert len(chunks) == 5
    for offset, length, digest in chunks:
        assert hashlib.sha256(expected[offset : offset + length]).hexdigest() == digest


def test_no_clobber_and_existing_recovery(setup):
    db, ssh, local, _ = setup
    row, source, dest, _ = example(setup, size=4)
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"keep")
    with pytest.raises(ValueError, match="Different destination"):
        transfers.run(db, ssh, row, local)
    assert dest.read_bytes() == b"keep"
    dest.write_bytes(source.read_bytes())
    transfers.run(db, ssh, row, local)
    assert db.get(row["id"])["state"] == "complete"


def test_invalid_expected_hash(setup):
    db, ssh, local, _ = setup
    row, _source, dest, _ = example(setup, size=33, sha="0" * 64)
    with pytest.raises(ValueError, match="supplied"):
        transfers.run(db, ssh, row, local)
    assert not dest.exists()


def test_source_changed(setup):
    db, ssh, local, _ = setup
    row, source, dest, args = example(setup, size=4)
    source.write_bytes(b"changed")
    with pytest.raises(ValueError, match="Source changed"):
        transfers.run(db, ssh, row, local)
    with pytest.raises(ValueError, match="Source changed"):
        transfers.enqueue(db, ssh, transfer_id=row["id"], **args)
    assert not dest.exists()


def test_disk_space(setup, monkeypatch):
    db, ssh, local, _ = setup
    row, _source, dest, args = example(setup, size=5)
    monkeypatch.setattr(bulk, "available", lambda _: 3)
    assert transfers.preview(ssh, **args)["action"] == "insufficient_space"
    with pytest.raises(ValueError, match="space"):
        transfers.run(db, ssh, row, local)
    assert not dest.exists()


@pytest.mark.parametrize(
    "path",
    [
        "uploads/../a.pth",
        "uploads/./a.pth",
        "uploads/x.py",
        "uploads/x/.file.zip",
        "datasets/a.pt",
        "/app/HuSheng/uploads/a.pt",
        "uploads//file.tar",
        "uploads/dir\\x.zip",
        "uploads/a:1.zip",
        "envs/test.bin",
        "uploads/dir /a.bin",
    ],
)
def test_restricted_upload_paths(path, tmp_path):
    with pytest.raises(ValueError):
        bulk.checked_path(tmp_path, path, "remote", True)


def test_local_exclusions(tmp_path):
    for name in (
        "04_数据/raw/.git/test.pt",
        "X:/02_Projects/科研/PSD_Dataset.rar",
        "../../a.zip",
        "C:/x.bin",
        "06_实验/runs/x.py",
    ):
        with pytest.raises(ValueError):
            bulk.checked_path(tmp_path, name, "local", True)


def test_offset_over_4_gib(tmp_path):
    client = bulk.Files(tmp_path, "remote")
    path = "datasets/large.zip"
    f = tmp_path / path
    f.parent.mkdir()
    offset = 2**32 + 7
    if os.name == "nt":
        import win32con
        import win32file
        import winioctlcon

        handle = win32file.CreateFile(
            str(f), win32con.GENERIC_WRITE, 0, None, win32con.CREATE_NEW, 0, None
        )
        try:
            win32file.DeviceIoControl(handle, winioctlcon.FSCTL_SET_SPARSE, None, 0)
        finally:
            handle.Close()
    with f.open("wb") as out:
        out.seek(offset)
        out.write(b"end")
    try:
        reply = client.handle(
            "read", path, False, offset=offset, length=3, stamp=bulk.fingerprint(f)
        )
        assert base64.b64decode(reply["data"]) == b"end"
    finally:
        f.unlink()


def test_partial_hardlink_rejected(setup):
    db, ssh, local, _ = setup
    row, source, dest, _ = example(setup, size=3)
    dest.parent.mkdir(parents=True)
    os.link(source, bulk.fragment(dest, row["id"]))
    with pytest.raises(ValueError, match="partial file"):
        transfers.run(db, ssh, row, local)


def test_invalid_hash_or_offset_cannot_append(setup):
    _, ssh, _, _ = setup
    row, _, dest, _ = example(setup, size=4)
    args = {
        "action": "append",
        "path": row["params"]["remote_path"],
        "write": True,
        "key": row["id"],
        "stamp": None,
        "data": "YQ==",
    }
    with pytest.raises(ValueError, match="checksum"):
        ssh.call("bulk", **args, sha="b" * 64, offset=0)
    with pytest.raises(ValueError, match="offset"):
        ssh.call("bulk", **args, sha=hashlib.sha256(b"a").hexdigest(), offset=1)
    assert not dest.exists()


def test_recreate_removed_destination(setup):
    db, ssh, local, _ = setup
    row, source, dest, args = example(setup, size=3)
    transfers.run(db, ssh, row, local)
    dest.unlink()
    row = transfers.enqueue(db, ssh, transfer_id=row["id"], **args)
    assert row["active"] and row["state"] == "queued"
    transfers.run(db, ssh, row, local)
    assert dest.read_bytes() == source.read_bytes()
    assert len(db.events()) == 2


def test_completion_cannot_race_pause(setup):
    db, ssh, local, _ = setup
    row, source, dest, _ = example(setup, size=3)

    def pause(q):
        if q["action"] == "publish":
            with pytest.raises(ValueError, match="published"):
                db.suspend(row["id"], "transfer")

    ssh.interrupt = pause
    transfers.run(db, ssh, row, local)
    assert (
        dest.read_bytes() == source.read_bytes()
        and db.get(row["id"])["state"] == "complete"
    )
