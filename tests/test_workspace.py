"""Offline only. Fake remote under pytest tmp_path, no network."""

import base64
import os
import subprocess
import sys
import threading
import zlib
from pathlib import Path

import pytest

import profiles
import projects
import server
import transport
import worker


class Loopback:
    def __init__(self):
        self.profile = profiles.Profile("lab", "example.invalid", 22, "mock")

    lock = threading.RLock()

    @staticmethod
    def call(op, **params):
        return worker.dispatch(op, **params)


@pytest.fixture
def tree(monkeypatch, tmp_path):
    remote = tmp_path / "远端"
    remote.mkdir()
    monkeypatch.setattr(worker, "BASE", remote)
    monkeypatch.setattr(server, "session", lambda _: Loopback())
    monkeypatch.chdir(remote)
    local = projects.current().local / projects.current().groups["scripts"][0]
    local.mkdir(parents=True)
    (local / "demo.py").write_text("print(1)", encoding="utf8")
    return local, remote / "tools/scripts"


def test_sync(tree):
    local, remote = tree
    paths = ["demo.py"]
    token = server.sync_preview("scripts", paths)["preview"]
    assert not remote.exists()
    assert server.sync_apply("scripts", paths, token)["verified"]
    assert (remote / "demo.py").read_bytes() == (local / "demo.py").read_bytes()
    assert server.search_files("tools/scripts", "*.py", "print")["hits"][0]["line"] == 1
    assert server.read_file("tools/scripts/demo.py", tail_bytes=3)["text"] == "(1)"
    assert server.sync_preview("scripts", paths)["unchanged"] == 1
    assert (
        server.sync_preview("scripts", paths, detail_level="detail")["files"][0][
            "action"
        ]
        == "same"
    )
    (remote / "demo.py").write_bytes(b"new")
    token = server.sync_preview("scripts", paths, "pull")["preview"]
    with pytest.raises(ValueError, match="Review"):
        server.sync_apply("scripts", paths, token, "pull")
    server.sync_apply("scripts", paths, token, "pull", True)
    assert (local / "demo.py").read_bytes() == b"new"


@pytest.mark.parametrize("side", [0, 1])
def test_stale(tree, side):
    _local, remote = tree
    remote.mkdir(parents=True)
    paths = ["demo.py"]
    token = server.sync_preview("scripts", paths)["preview"]
    (tree[side] / paths[0]).write_bytes(b"concurrent")
    with pytest.raises(ValueError, match="changed"):
        server.sync_apply("scripts", paths, token, replace=True)
    assert (tree[side] / paths[0]).read_bytes() == b"concurrent"


@pytest.mark.parametrize(
    "name",
    [
        "../a.py",
        "/a.py",
        "D:/a.py",
        "x\\a.py",
        "envs/a.py",
        "experiments/a.py",
        ".env",
        "data/a.py",
        "x.pt",
        "NUL.py" if os.name == "nt" else ".hidden/a.py",
    ],
)
def test_paths(tree, name):
    with pytest.raises(ValueError):
        server.sync_preview("scripts", [name])


@pytest.mark.parametrize(
    "name",
    [
        "../a.py",
        "/etc/passwd",
        "envs/a.py",
        "code/MambaIR/experiments/a.py",
        "code/MambaIR/.git/x.py",
    ],
)
def test_remote_paths(tree, name):
    with pytest.raises(ValueError):
        worker.safe(name, True)


def test_limit_and_conflict(tree):
    local, remote = tree
    path = local / "demo.py"
    with pytest.raises(ValueError):
        worker.atomic(path, b"other", "mismatch")
    assert path.read_bytes() == b"print(1)"
    with pytest.raises(ValueError):
        worker.atomic(path, b"1" * (worker.LIMIT + 1), None)
    assert not remote.exists()


def test_results(tree):
    p = Path("evaluations/out.csv")
    p.parent.mkdir()
    p.write_bytes(b"id,score\n")
    result = server.fetch_result(p.as_posix())
    dest = Path(result["path"])
    assert dest.read_bytes() == p.read_bytes()
    dest.write_bytes(b"modified")
    with pytest.raises(ValueError):
        server.fetch_result(p.as_posix())
    assert dest.read_bytes() == b"modified"
    with pytest.raises(ValueError):
        server.fetch_result("runs/../../a.csv")


def test_job_contract(tree, monkeypatch):
    _local, remote = tree
    remote.mkdir(parents=True)
    (remote / "demo.py").write_bytes(b"print(1)")
    with pytest.raises(ValueError):
        server.job_start(
            "tools/scripts/demo.py", [], "0;1", "tools/scripts", monitor=False
        )
    captured = {}

    def fake_popen(cmd, **kwargs):
        captured.update(kwargs, cmd=cmd)
        return type("Process", (), {"pid": 123})

    monkeypatch.setattr(worker, "ticks", lambda _: "456")
    monkeypatch.setattr(worker.subprocess, "Popen", fake_popen)
    job = server.job_start(
        "tools/scripts/demo.py",
        ["--label", "two words"],
        "1",
        "tools/scripts",
        monitor=False,
    )
    assert (
        captured["start_new_session"] and captured["env"]["CUDA_VISIBLE_DEVICES"] == "1"
    )
    assert captured["cmd"][-1] == "two words"
    monkeypatch.setattr(worker, "ticks", lambda _: "789")
    assert server.job_stop(job["job_id"])["state"] == "unknown"
    (worker.job_dir(job["job_id"]) / "exit.json").write_text('{"returncode":1}')
    assert server.job_list()["result"][0]["state"] == "finished"
    assert server.job_status(job["job_id"])["returncode"] == 1
    with pytest.raises(ValueError):
        server.job_stop("../other")


def test_runner_exit(tmp_path):
    subprocess.run(
        [
            sys.executable,
            "-IBu",
            "-c",
            worker.RUNNER,
            str(tmp_path),
            sys.executable,
            "-c",
            "raise SystemExit(3)",
        ],
        check=True,
    )
    assert '"returncode": 3' in (tmp_path / "exit.json").read_text()


def test_framing():
    data = os.urandom(100000)
    frame = transport.pack(data)
    assert frame.endswith(transport.END)
    assert max(map(len, frame.splitlines())) <= 1800
    assert zlib.decompress(base64.b64decode(frame[:-3])) == data


def test_diff(tree, monkeypatch):
    calls = []
    original = Loopback.call

    def trace(op, **kw):
        calls.append((op, kw))
        return original(op, **kw)

    monkeypatch.setattr(Loopback, "call", staticmethod(trace))
    local, remote = tree
    remote.mkdir(parents=True)
    (local / "demo.py").write_bytes(b"hello\r\n")
    (remote / "demo.py").write_bytes(b"hello\n")
    assert server.sync_diff("scripts", "demo.py")["same_normalized_text"]
    assert calls == [("get", {"path": "tools/scripts/demo.py", "source": True})]
    with pytest.raises(ValueError):
        worker.dispatch("get", path="datasets/blocked.py", source=True)
    (local / "demo.py").write_bytes(b"other\n")
    assert "+hello" in server.sync_diff("scripts", "demo.py")["diff"]
