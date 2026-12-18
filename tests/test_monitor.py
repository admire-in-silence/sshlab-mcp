"""Offline checks for monitor defaults, polling, event persistence and lifecycle."""

import time

import pytest

import background
import profiles
import server
import watch
from ledger import Ledger

ID = "a" * 32


class MockSSH:
    def __init__(self):
        self.profile = profiles.Profile("lab", "example.invalid", 22, "mock")
        self.result = {"state": "running", "job_id": ID, "gpus": "1", "started": 0}
        self.calls = []

    def call(self, op, **args):
        self.calls.append((op, args))
        if op == "snapshot":
            return {"paths": [args["script"]], "environment": {}}
        if op == "inspect":
            import hashlib

            return {
                args["paths"][0]: {
                    "content": "",
                    "sha256": hashlib.sha256(b"").hexdigest(),
                }
            }
        if isinstance(self.result, Exception):
            raise self.result
        return self.result.copy()

    def close(self):
        pass


@pytest.fixture
def session(monkeypatch, tmp_path):
    db = Ledger(tmp_path / "local")
    ssh = MockSSH()
    monkeypatch.setattr(
        server.training.uuid, "uuid4", lambda: type("Identity", (), {"hex": ID})()
    )
    monkeypatch.setattr(server, "session", lambda _: ssh)
    monkeypatch.setattr(server, "for_profile", lambda profile: db)
    monkeypatch.setattr(background, "ensure", lambda db, kind: True)
    return db, ssh


@pytest.mark.parametrize(
    "rc,state", [(0, "succeeded"), (1, "failed"), (-15, "stopped")]
)
def test_alert_once_after_restart(session, rc, state):
    db, ssh = session
    watch.watch(db, ID)
    watch.check(db, ssh, db.get(ID))
    assert db.get(ID)["due"] > time.time() + 58
    assert not db.events()
    ssh.result.update(state="finished", returncode=rc, ended=100)
    row = db.get(ID)
    watch.check(db, ssh, row)
    assert db.get(ID)["state"] == state and not db.pending("watch")
    assert len(db.events()) == 1
    assert db.events()[0]["delivery"] == "waiting"
    db = Ledger(db.folder)
    sent = []
    watch.notify(db, lambda t, b: sent.append((t, b)))
    watch.check(db, ssh, row)
    watch.notify(db, lambda t, b: sent.append((t, b)))
    assert len(sent) == 1 and str(rc) in sent[0][1]
    assert db.events()[0]["delivery"] == "terminal_log"
    assert not watch.watch(db, ID)["active"]


def test_default_monitor(session):
    db, ssh = session
    result = server.job_start("code/MambaIR/basicsr/train.py", [], "1")
    assert result["monitoring"] and db.get(ID)["params"]["interval"] == 60
    assert [op for op, _ in ssh.calls] == ["snapshot", "inspect", "start"]
    server.monitor_start(ID, 20)
    assert db.get(ID)["params"]["interval"] == 20
    server.monitor_stop(ID)
    assert not db.pending("watch")
    assert not any(args.get("stop") for _, args in ssh.calls)
    assert server.monitor_status(ID)["tasks"][0]["state"] == "paused"


def test_job_submitted_monitor_failure(session, monkeypatch):
    db, ssh = session

    def failed(*_):
        raise OSError

    monkeypatch.setattr(background, "ensure", failed)
    result = server.job_start("tools/scripts/demo.py", [], "1")
    assert result["job_id"] == ID and not result["monitoring"] and "warning" in result
    assert sum(op == "start" for op, _ in ssh.calls) == 1 and db.pending("watch")


def test_disable_and_invalid_interval(session):
    db, ssh = session
    assert not server.job_start("tools/scripts/demo.py", [], "1", monitor=False)[
        "monitoring"
    ]
    assert not db.pending("watch")
    with pytest.raises(ValueError):
        server.job_start("demo", [], "0", interval_seconds=0)
    with pytest.raises(ValueError):
        server.monitor_start("../../hi")
    assert sum(op == "start" for op, _ in ssh.calls) == 1


def test_unknown_never_marks_complete(session):
    db, ssh = session
    watch.watch(db, ID)
    ssh.result = {"state": "unknown", "job_id": ID}
    for _ in range(5):
        watch.check(db, ssh, db.get(ID))
    assert db.pending("watch") and [e["name"] for e in db.events()] == ["unknown"]
    ssh.result = {"state": "running", "job_id": ID}
    watch.check(db, ssh, db.get(ID))
    assert db.get(ID)["state"] == "running"


def test_offline_recovery(session):
    db, ssh = session
    watch.watch(db, ID)
    ssh.result = RuntimeError("link lost")
    for _ in range(4):
        background.process(db, ssh, db.get(ID))
    assert db.get(ID)["state"] == "unavailable" and db.pending("watch")
    assert len(db.events()) == 1 and db.events()[0]["name"] == "offline"
    ssh.result = {"state": "finished", "job_id": ID, "returncode": 0}
    background.process(db, ssh, db.get(ID))
    assert len(db.events()) == 2 and not db.pending("watch")

    def failed(title, message):
        raise OSError("log unavailable")

    watch.notify(db, failed)
    assert all(e["delivery"] == "journal_only" for e in db.events())


def test_stale_observation_cannot_unpause(session):
    db, ssh = session
    row = watch.watch(db, ID)
    db.suspend(ID, "watch")
    ssh.result.update(state="finished", returncode=0)
    watch.check(db, ssh, row)
    assert not db.events() and db.get(ID)["state"] == "paused"
    assert watch.watch(db, ID, 120)["active"]


def test_exclusive_process_per_queue(session):
    db, _ = session
    with background.exclusive(db, "watch") as acquired:
        assert acquired and background.alive(db, "watch")
        assert not background.alive(db, "transfer")
    assert not background.alive(db, "watch")


def test_consumer_finishes_and_leaves_no_pending(session):
    db, ssh = session
    watch.watch(db, ID)
    ssh.result.update(state="finished", returncode=0)
    messages = []
    background.consume(db, "watch", ssh, lambda t, b: messages.append(b))
    assert len(messages) == 1 and not db.pending("watch")
    assert server.monitor_status(ID)["notifications"][0]["delivery"] == "terminal_log"


def test_transfer_retry_budget(session, monkeypatch):
    db, ssh = session

    def failed(*args):
        raise ConnectionError("lost")

    monkeypatch.setattr(background.transfers, "run", failed)
    db.enqueue(ID, "transfer", {})
    for _ in range(5):
        background.process(db, ssh, db.get(ID))
        assert db.get(ID)["state"] == "retrying"
    background.process(db, ssh, db.get(ID))
    assert db.get(ID)["state"] == "blocked" and not db.pending("transfer")
    assert server.transfer_resume(ID)["task"]["active"]
    assert server.transfer_pause(ID)["state"] == "paused"
