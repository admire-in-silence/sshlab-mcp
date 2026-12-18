"""Synthetic Linux process records and local-only recovery scenarios."""

import hashlib
import json
from pathlib import Path

import pytest

import background
import bulk
import ledger
import server
import training
import watch
import worker

pytest_plugins = ["test_index"]


@pytest.fixture
def job(tree, monkeypatch):
    db, ssh, root = tree
    (root / "train.py").write_text("pass")
    (root / "opt.yml").write_text(
        "manual_seed: 2\ndatasets:\n  train:\n    meta_info_file: metadata.txt\n"
    )
    (root / "metadata.txt").write_text("train_split_01")
    monkeypatch.setattr(worker, "ticks", lambda pid: "890")
    monkeypatch.setattr(worker, "boot_id", lambda: "boot1")
    launches = []

    def launch(*args, **kw):
        launches.append(args)
        return type("P", (), {"pid": 67890})

    monkeypatch.setattr(worker.subprocess, "Popen", launch)
    monkeypatch.setattr(worker.os, "getpgid", lambda pid: pid, raising=False)
    req = {
        "script": "code/MambaIR/train.py",
        "args": ["-opt", "opt.yml"],
        "gpus": "2",
        "cwd": "code/MambaIR",
    }
    result = training.submit(db, ssh, **req)
    return db, ssh, result, req, launches


def test_recover_fresh_database(job, tmp_path):
    _db, ssh, job, req, launches = job
    lost = ledger.Ledger(tmp_path / "other", profile=ssh.profile)
    recovered = training.submit(lost, ssh, **req)
    assert job["job_id"] == recovered["job_id"] and len(launches) == 1
    assert recovered["recovered"] and recovered.get("warning")
    assert recovered["experiment_id"] == job["experiment_id"]
    with lost.db() as c:
        row = c.execute(
            "SELECT * FROM experiments WHERE experiment_id=?", (job["experiment_id"],)
        ).fetchone()
        assert (
            not row["code_hash"]
            and json.loads(row["metadata"])["recovered_without_snapshot"]
        )
        reused = c.execute(
            "SELECT submission_id FROM submissions WHERE task_status='REUSED'"
        ).fetchone()[0]
        assert not c.execute(
            "SELECT 1 FROM experiments WHERE experiment_status='FAILED'"
        ).fetchone()
    assert (
        training.submit(lost, ssh, submission_id=reused, **req)["job_id"]
        == job["job_id"]
        and len(launches) == 1
    )
    assert (
        training.submit(lost, ssh, **req)["job_id"] == job["job_id"]
        and len(launches) == 1
    )


def test_remote_receipt_and_reboot(job, monkeypatch):
    db, ssh, job, req, _ = job
    folder = worker.job_dir(job["job_id"])
    p = folder / "job.json"
    metadata = json.loads(p.read_bytes())
    (folder / "runner.json").write_text(
        json.dumps({"pid": metadata.pop("pid"), "ticks": metadata.pop("ticks")})
    )
    p.write_text(json.dumps(metadata))
    original = Path.read_bytes

    def cmd(path):
        if path.name == "cmdline":
            return b"\0".join((worker.RUNNER.encode(), str(folder).encode()))
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", cmd)
    assert worker.status(job["job_id"])["state"] == "running"
    monkeypatch.setattr(worker, "boot_id", lambda: "boot2")
    assert worker.status(job["job_id"], stop=True)["state"] == "unknown"
    with pytest.raises(ValueError, match="Configuration differs"):
        training.submit(db, ssh, config_path="code/MambaIR/other.yml", **req)


def test_log_offset_and_step_assignment(job):
    db, ssh, job, _req, _ = job
    key = job["job_id"]
    log = worker.job_dir(key) / "output.log"
    log.write_bytes(b"iter: 10, loss: 0.45\npsnr: 32.0\niter: 20, loss: 0.35\niter: 30")
    row = watch.watch(db, key, 120)
    watch.check(db, ssh, row)
    cursor = db.get(key)["detail"]["log_cursor"]
    assert db.get(key)["detail"]["metrics"] == {"iter": 20, "loss": 0.35}
    assert worker.status(key, 16384, log_cursor=cursor)["tail"] == ""
    with log.open("ab") as f:
        f.write(b", loss: 0.05\n")
    assert (
        worker.status(key, 16384, log_cursor=cursor)["tail"] == "iter: 30, loss: 0.05\n"
    )
    watch.check(db, ssh, db.get(key))
    assert db.get(key)["detail"]["metrics"] == {"iter": 30, "loss": 0.05}
    metrics = server.experiment_metrics(job["experiment_id"])["metrics"]
    assert [(m["step"], m["value"]) for m in metrics if m["name"] == "psnr"] == [
        (10, 32.0)
    ]
    assert {m["step"] for m in metrics if m["name"] == "loss"} == {10, 20, 30}
    db.suspend(key, "watch")
    assert watch.watch(db, key)["params"] == {"interval": 120, "mode": "fixed"}
    log.write_bytes(b"iter: 1, loss: 1.5\n")
    assert "iter: 1," in worker.status(key, 16384, log_cursor=cursor)["tail"]


def test_artifact_hash_and_manifest(job):
    _db, ssh, job, _req, _ = job
    eid = job["experiment_id"]
    manifest = server.experiment_details(eid)
    assert (
        manifest["dataset_manifest_hash"]
        == hashlib.sha256(b"train_split_01").hexdigest()
    )
    results = worker.BASE / "evaluations"
    results.mkdir()
    (results / "scores.json").write_bytes(b'{"PSNR":34.0}')
    wt = results / "weight.pth"
    wt.write_bytes(b"first weight")
    path = "evaluations/weight.pth"
    original = ssh.call
    fs = bulk.Files(worker.BASE, "remote")

    def endpoint(op, **kw):
        if op == "bulk":
            return fs.handle(**kw)
        return original(op, **kw)

    ssh.call = endpoint
    server.experiment_artifacts(
        eid, source="live", paths=[path, "evaluations/scores.json"], verify_paths=[path]
    )
    hashes = {
        r["path"]: r.get("sha256")
        for r in server.experiment_artifacts(eid, source="live")["artifacts"]
    }
    assert hashes[path] == hashlib.sha256(wt.read_bytes()).hexdigest()
    wt.write_bytes(b"changed model")
    updated = server.experiment_artifacts(eid, source="live")
    assert updated["unconfirmed"] == 1
    assert (
        next(x["sha256"] for x in updated["artifacts"] if x["path"] == path)
        == hashes[path]
    )
    assert path in server.experiment_details(eid)["metadata"]["paths"]


def test_incremental_artifact_read_still_checks_explicit_live(job):
    import experiments

    db, ssh, task, _, _ = job
    results = worker.BASE / "evaluations"
    results.mkdir()
    names = ["evaluations/a.json", "evaluations/b.json"]
    for name in names:
        (worker.BASE / name).write_bytes(b'{"PSNR":34.0}')
    batches = []

    def record(op, kw):
        if op == "inspect":
            batches.append(kw["paths"])

    ssh.before = record
    key = task["job_id"]
    experiments.collect(db, ssh, key, names)
    assert len(batches) == 1 and set(batches[0]) == set(names)
    experiments.collect(db, ssh, key, incremental=True)
    assert len(batches) == 1
    (worker.BASE / names[1]).write_bytes(b'{"PSNR":36}')
    experiments.collect(db, ssh, key, incremental=True)
    assert batches[1:] == [[names[1]]]
    experiments.collect(db, ssh, key)
    assert len(batches) == 3 and set(batches[-1]) == set(names)


def test_interleaved_unknown_and_disconnect(job):
    db, ssh, job, _req, _ = job
    key = job["job_id"]
    ssh.close = lambda: None
    watch.watch(db, key)
    original = ssh.call

    def fail(op, **kwargs):
        raise RuntimeError("interrupted")

    for fn in [fail, original, fail, original]:
        ssh.call = fn
        background.process(db, ssh, db.get(key))
    assert len(db.events()) == 1
    (worker.job_dir(key) / "exit.json").write_text('{"returncode":0}')
    background.process(db, ssh, db.get(key))
    assert not db.get(key)["active"] and len(db.events()) == 2
    assert "恢复" in db.events()[0]["message"]


def test_simulated_sleep(job, monkeypatch):
    db, ssh, job, _req, _ = job
    key = job["job_id"]
    watch.watch(db, key, 600)
    db.record(key, "running", {}, delay=600)
    closed = []
    ssh.close = lambda: closed.append(1)
    baseline = background.time.time()
    clock = [baseline]
    monkeypatch.setattr(background.time, "time", lambda: clock[0])

    def simulate_resume(_):
        assert clock[0] == baseline, "Consumer did not finish after resuming"
        clock[0] += 120

    monkeypatch.setattr(background.time, "sleep", simulate_resume)
    (worker.job_dir(key) / "exit.json").write_text('{"returncode":0}')
    background.consume(db, "watch", ssh)
    assert closed and db.get(key)["state"] == "succeeded"
    assert clock[0] == baseline + 120
