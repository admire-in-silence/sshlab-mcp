import concurrent.futures
import sqlite3

import pytest

import ledger
import schema
from ledger import Ledger


def legacy(path):
    with sqlite3.connect(path / "tasks.sqlite3") as c:
        c.executescript(ledger.SCHEMA)
        c.execute(
            "INSERT INTO work VALUES (?,'watch','{}',1,'queued','{}',1,1)", ("a" * 32,)
        )
    c.close()


def test_upgrade(tmp_path):
    legacy(tmp_path)
    db = Ledger(tmp_path)
    assert db.integrity() and db.get("a" * 32)["active"]
    with db.db() as c:
        assert c.execute("pragma journal_mode").fetchone()[0] == "wal"
        assert c.execute("pragma foreign_keys").fetchone()[0] == 1
        assert c.execute("SELECT revision FROM scheduler_jobs").fetchone()[0] == 1
    assert len(list(tmp_path.glob("before*"))) == 1


def test_rollback(tmp_path, monkeypatch):
    legacy(tmp_path)
    with monkeypatch.context() as m:
        m.setattr(schema, "DDL", schema.DDL + ";BAD SQL;")
        with pytest.raises(sqlite3.Error):
            Ledger(tmp_path)
    c = sqlite3.connect(tmp_path / "tasks.sqlite3")
    assert c.execute("pragma user_version").fetchone()[0] == 0
    assert len(c.execute("SELECT * FROM work").fetchone()) == 8
    c.close()
    assert Ledger(tmp_path).integrity()


def test_revision(tmp_path):
    d = Ledger(tmp_path)
    k = "c" * 32
    row = d.enqueue(k, "watch", {"interval": 86400})
    new = d.enqueue(k, "watch", {"interval": 15})
    assert not d.record(k, "running", {}, revision=row["revision"], delay=86400)
    assert d.get(k)["due"] == new["due"]
    k = "d" * 32
    old = d.enqueue(k, "transfer", {})
    d.record(k, "retrying", {"retries": 5}, delay=80)
    due = d.get(k)["due"]
    assert d.enqueue(k, "transfer", {})["due"] == due
    d.suspend(k, "transfer")
    d.enqueue(k, "transfer", {})
    assert not d.record(k, "failed", {}, revision=old["revision"])


def test_parallel(tmp_path):
    def one(i):
        d = Ledger(tmp_path)
        d.enqueue(f"{i:032x}", "watch", {"interval": 60})
        assert d.integrity()

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(one, range(30)))
    assert len(Ledger(tmp_path).rows("watch")) == 30


def test_corrupt(tmp_path):
    (tmp_path / "tasks.sqlite3").write_bytes(b"broken format" * 100)
    with pytest.raises(sqlite3.DatabaseError):
        Ledger(tmp_path)
