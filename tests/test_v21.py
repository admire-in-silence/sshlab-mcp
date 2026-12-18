"""Scoped V2.1 tests. All endpoints here are temporary or synthetic."""

import base64
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

import pytest

import background
import bulk
import responses
import server
import training
import transfers
import transport
import watch
import worker

pytest_plugins = ["test_index"]


def test_offline_cache_and_paging(tree):
    _db, ssh, root = tree
    source = "class Example:\n    def run(self, arg):\n        return arg+1\n"
    for n in range(37):
        (root / f"file{n}.py").write_text(source)
    (root / "abc.yml").write_text("train:\n  optim_g:\n    lr: 0.001\n")
    assert server.workspace_refresh()["complete"]
    ssh.calls.clear()
    hits = []
    cursor = ""
    while True:
        data = server.search_symbols("Example.run", source="cache", cursor=cursor)
        hits += data["hits"]
        if not data["has_more"]:
            break
        cursor = data["next_cursor"]
    assert len(hits) == len({r["path"] for r in hits}) == 37
    assert (
        server.search_config("learning_rate", source="cache")["hits"][0]["value"]
        == "0.001"
    )
    assert server.workspace_status()["indexed"] == 39
    assert server.search_files()["total"] == 37
    assert not ssh.calls
    assert "return arg" in server.read_symbol(hits[0]["path"], "Example.run")["text"]
    with pytest.raises(ValueError):
        server.read_symbol(hits[0]["path"], "Missing")
    (root / "file1.py").write_text("a=4")
    server.workspace_refresh()
    with pytest.raises(ValueError):
        server.search_symbols("Example.run", source="cache", cursor=cursor)


def test_continuation(tree):
    _db, _ssh, root = tree
    text = "中文" * 4111 + "\n" + "print('hi')\n" * 90
    (root / "file.py").write_bytes(text.encode())
    cursor = ""
    chunks = []
    while True:
        data = server.read_file("code/MambaIR/file.py", cursor=cursor)
        chunks.append(data["text"])
        if not data["has_more"]:
            break
        cursor = data["next_cursor"]
    assert "".join(chunks) == text and all(len(x) <= 4000 for x in chunks)


def test_compare_config_and_eligibility(tree):
    _db, _ssh, root = tree
    (root / "a.yml").write_text("train:\n  lr: 1e-4\n")
    (root / "b.yml").write_text("train:\n  lr: 2e-4\n")
    changes = server.compare_configs("code/MambaIR/a.yml", "code/MambaIR/b.yml")[
        "changes"
    ]
    assert changes == [
        {
            "change": "modified",
            "name": "train.lr",
            "kind": "config",
            "before": "1e-4",
            "after": "2e-4",
        }
    ]
    data = root / "basicsr/data"
    data.mkdir(parents=True)
    (data / "foo.py").write_text("def main():pass")
    (data / "bar.yml").write_text("key:pass")
    assert server.search_files(needle="pass", pattern="*")["total"] == 1
    with pytest.raises(ValueError):
        server.sync_preview("mambair", ["basicsr/data/foo.py"])


def test_concurrent_recovery(tree, monkeypatch):
    db, ssh, root = tree
    script = "code/MambaIR/train.py"
    (root / "train.py").write_text("pass")
    submitted = threading.Event()
    allow = threading.Event()

    def before(op, params):
        if op == "start":
            submitted.set()
            allow.wait(10)

    ssh.before = before
    launches = []

    def fake(cmd, **kw):
        launches.append(cmd)
        return type("Process", (), {"pid": 42})

    monkeypatch.setattr(worker.subprocess, "Popen", fake)
    monkeypatch.setattr(worker, "ticks", lambda _: "1234")
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(
            copy_context().run,
            training.submit,
            db,
            ssh,
            script,
            [],
            "code/MambaIR",
            "1",
        )
        assert submitted.wait(10)
        other = training.submit(db, ssh, script, [], "code/MambaIR", "1")
        allow.set()
        first = future.result()
    assert other["job_id"] == first["job_id"] and len(launches) == 1
    key = first["job_id"]
    worker.job_dir(key).joinpath("exit.json").write_text('{"returncode":0}')
    found = training.submit(
        db,
        ssh,
        script,
        [],
        "code/MambaIR",
        "1",
        submission_id=key,
        allow_duplicate=True,
    )
    assert (
        found["job_id"] == key and found["state"] == "finished" and len(launches) == 1
    )
    with pytest.raises(ValueError):
        training.submit(
            db, ssh, script, ["different"], "code/MambaIR", "1", submission_id=key
        )


def test_lost_submit_and_experiment(tree, monkeypatch):
    _db, ssh, root = tree
    (root / "train.py").write_text("print(1)")
    (root / "opt.yml").write_text("manual_seed: 11\ntrain:\n  total_iter: 10\n")
    (root / "data.tsv").write_text("subset-1")
    script = "code/MambaIR/train.py"
    launches = []

    def fake(cmd, **kw):
        launches.append(cmd)
        return type("Process", (), {"pid": 2000012})

    monkeypatch.setattr(worker.subprocess, "Popen", fake)
    monkeypatch.setattr(worker, "ticks", lambda _: "1234")
    monkeypatch.setattr(worker.os, "getpgid", lambda _: 0, raising=False)
    fn = ssh.call

    def lost(op, **kw):
        result = fn(op, **kw)
        if op == "start":
            raise ConnectionError()
        return result

    ssh.call = lost
    args = [script, ["-opt", "opt.yml"], "0"]
    opts = {
        "monitor": False,
        "dataset_manifest": "code/MambaIR/data.tsv",
        "split": "subset-1",
    }
    a = server.job_start(*args, **opts)
    assert a["state"] == "unknown"
    ssh.call = fn
    b = server.job_start(*args, **opts)
    assert a["job_id"] == b["job_id"] and len(launches) == 1
    (root / "train.py").write_text("print(2)")
    (root / "opt.yml").write_text("manual_seed: 11\ntrain:\n  total_iter: 20\n")
    second = server.job_start(*args, **opts, allow_duplicate=True)
    assert second["job_id"] != a["job_id"] and len(launches) == 2
    eid = a["experiment_id"]
    assert server.experiment_details(eid, snapshot_path=script)["text"] == "print(1)"
    assert server.experiment_details(eid)["random_seed"] == "11"
    assert any(
        x.get("name") == "train.total_iter"
        for x in server.experiment_compare(eid, second["experiment_id"])["differences"]
    )
    out = worker.BASE / "evaluations"
    out.mkdir()
    (out / "scores.json").write_text('{"psnr":32.75,"ssim":0.945}')
    (out / "model.pth").write_bytes(b"opaque")
    server.experiment_artifacts(
        eid, source="live", paths=["evaluations/scores.json", "evaluations/model.pth"]
    )
    assert (
        server.experiment_list(artifact_path="evaluations/model.pth")["experiments"][0][
            "experiment_id"
        ]
        == eid
    )
    assert len(server.experiment_metrics(eid)["metrics"]) == 2
    assert server.experiment_status(eid)["experiment_status"] == "UNKNOWN"


def test_intervals():
    assert [
        watch.interval_for(200, e)
        for e in [0, 120, 121, 600, 601, 1800, 1801, 7200, 7201]
    ] == [15, 15, 30, 30, 60, 60, 120, 120, 300]
    assert [watch.interval_for(t, None) for t in [0, 119, 120, 599, 600, 3600]] == [
        15,
        15,
        60,
        60,
        120,
        300,
    ]
    m = watch.parse_metrics(
        "Total epochs: 10; iters: 20,000.\n[epoch:  0, iter: 1,000, lr:(2.000e-04,)] [eta: 1 day, 1:04:33] l_pix: 5.5e-3\n # psnr: 35.115 # ssim: 0.9"
    )
    assert (
        m["iter"] == 1000
        and m["total_iter"] == 20000
        and m["eta_seconds"] == 90273
        and m["l_pix"] == 0.0055
        and m["ssim"] == 0.9
    )
    policy = watch.schedule({}, {"started": 0, "tail": "iter: 500 eta: 0:01:25"}, 1000)
    assert policy["effective_interval"] == 15
    policy = watch.schedule(
        dict(policy, checked_at=1000),
        {"started": 0, "tail": "iter: 505 eta: 4:01:25"},
        1015,
    )
    assert policy["effective_interval"] == 15
    assert (
        watch.schedule(policy, {"started": 0, "tail": "End of training"}, 1600)[
            "smoothed_eta"
        ]
        is None
    )


def test_stale_retry_and_recovery(tree, monkeypatch):
    db, ssh, _root = tree
    key = "a" * 32
    ssh.close = lambda: None
    watch.watch(db, key, 86400)
    stale = db.get(key)
    watch.watch(db, key, 15)

    def ok(op, **kw):
        return {"job_id": key, "state": "running", "tail": "End of training"}

    ssh.call = ok
    watch.check(db, ssh, stale)
    assert db.get(key)["due"] < time.time() + 1
    for _ in range(2):

        def offline(op, **args):
            raise RuntimeError("link lost")

        ssh.call = offline
        for delay in [15, 30, 60, 120, 300]:
            background.process(db, ssh, db.get(key))
            assert abs(db.get(key)["due"] - time.time() - delay) < 2
        ssh.call = ok
        background.process(db, ssh, db.get(key))
    assert db.get(key)["active"] and len(db.events()) == 4
    background.recover_due(db, "watch")
    assert db.get(key)["due"] <= time.time()


def test_hash_reset():
    calls = []

    def endpoint(action, **params):
        calls.append(params)
        if len(calls) == 2:
            raise ValueError("Stale hash context")
        return {"bytes": 1, "token": "t", "sha": "ok" if len(calls) == 3 else None}

    assert transfers.checksum(endpoint, [1], 1, "", lambda _: None) == "ok"
    assert calls[2]["token"] is None


def test_bulk_frame():
    for n in (1, 2, 4):
        raw = os.urandom(n * bulk.BLOCK)
        data = base64.b64encode(raw).decode()
        frame = transport.frame("bulk", {"action": "append", "data": data})
        assert frame.startswith(b"!") and max(map(len, frame.splitlines())) <= 1800
        assert base64.b64decode(b"".join(frame[:-3].splitlines()).split(b":")[1]) == raw


def test_token_budget():
    jobs = [
        {
            "job_id": f"{i:032x}",
            "state": "running",
            "command": [
                "python",
                "train.py",
                "--config",
                "code/MambaIR/options/train/experiment_001.yml",
            ]
            + ["--arg"] * 28,
            "gpus": "0",
            "started": 1756789111.0,
            "log": "runs/sshlab_mcp/gpu01/" + f"{i:032x}" + "/output.log",
        }
        for i in range(50)
    ]
    compact = responses.page(
        [responses.compact_job(r) for r in jobs], "result", 0, "", "compact", 5, 2000
    )
    status = dict(
        jobs[0],
        tail=("iter: 1,000, lr:(2e-4,) eta: 1:00:00 l_pix: 0.1234\n" * 200)[-8192:],
    )
    assert len(json.dumps(compact)) < len(json.dumps(jobs)) * 0.10
    assert (
        len(json.dumps(responses.compact_job(status))) < len(json.dumps(status)) * 0.15
    )
