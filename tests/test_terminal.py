"""Run the actual hidden worker and terminal in an isolated workspace with a fake training job."""

import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

import background
import profiles
import projects
import terminal
import watch
from ledger import Ledger


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(profiles, "CONFIG", tmp_path / "sshlab-mcp" / "servers.toml")
    profiles.register(profiles.Profile("lab", "example.invalid", 22, "mock"))
    folder = tmp_path / "切换 目录" / "legacy" / "sshlab_mcp"
    folder.mkdir(parents=True)
    for n in (
        "launch",
        "cli",
        "projects",
        "project_rules",
        "timings",
        "profiles",
        "background",
        "ledger",
        "schema",
        "watch",
        "terminal",
        "transfers",
        "bulk",
    ):
        shutil.copy2(Path(__file__).resolve().parents[1] / "src" / (n + ".py"), folder)
    (folder / "transport.py").write_text(
        """
from pathlib import Path
class Workspace:
    def __init__(self,profile): self.profile = profile
    def call(self,op,job_id,size,**kwargs):
        assert op=="status"
        return {"job_id":job_id,"state":"finished","gpus":"3","returncode":0}
    def close(self): pass
""",
        encoding="utf-8",
    )
    return folder


def test_silent_process_and_terminal_wait(isolated):
    db = Ledger(projects.current().state / "servers" / profiles.select().scope)
    job = "b" * 32
    watch.watch(db, job)
    # The parent must end before the viewer receives the event.
    command = """from ledger import Ledger
from background import ensure
import projects
projects.PROJECT.set(projects.catalog()['demo'])
assert ensure(Ledger(),"watch")
"""
    subprocess.run(
        [sys.executable, "-c", command], cwd=isolated, check=True, timeout=15
    )
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "cli.py", "--project", "demo", "--wait", job],
        cwd=isolated,
        capture_output=True,
        encoding="utf8",
        timeout=12,
        check=True,
    )
    assert result.stdout.count("训练进程正常结束") == 1 and "退出码 0" in result.stdout
    for _ in range(40):
        if not background.alive(db, "watch"):
            break
        time.sleep(0.05)
    assert not background.alive(db, "watch")
    assert (db.folder / "terminal.log").read_text(encoding="utf8").count(job) >= 1
    assert db.events()[0]["delivery"] == "terminal_log"
    assert not result.stderr


def test_terminal_safe_replay(tmp_path, capsys):
    db = Ledger(tmp_path)
    key = "a" * 32
    watch.watch(db, key)
    db.record(
        key,
        "failed",
        {"returncode": 1},
        finish=True,
        event=("exit", "训练进程异常退出", "\x1b[32m\n示例"),
    )
    terminal.render(db, "once")
    out = capsys.readouterr().out
    assert "当前没有正在运行" in out
    assert "\x1b" not in out and "示例" in out.splitlines()[0]
    assert out.count("训练进程异常退出") == 1


def test_detached_worker_stays_on_original_server(isolated):
    original = profiles.select()
    other = profiles.Profile("lab2", "other.invalid", 22, "mock")
    profiles.register(other)
    folder = projects.current().state / "servers"
    db = Ledger(folder / original.scope, profile=original)
    other_db = Ledger(folder / other.scope, profile=other)
    key = "7" * 32
    for local in (db, other_db):
        watch.watch(local, key)
        local.record(key, "queued", {}, delay=2)
    profiles.activate(other)
    command = """from ledger import Ledger
from background import ensure
import projects
projects.PROJECT.set(projects.catalog()['demo'])
import profiles
assert profiles.select().alias=='lab2'
assert ensure(Ledger(profile=profiles.select('lab')),'watch')
"""
    subprocess.run(
        [sys.executable, "-c", command], cwd=isolated, check=True, timeout=12
    )
    for _ in range(100):
        if not background.alive(db, "watch") and not db.pending("watch"):
            break
        time.sleep(0.05)
    assert db.get(key)["state"] == "succeeded"
    assert other_db.get(key)["state"] == "queued" and not other_db.events()
    assert not (other_db.folder / "terminal.log").exists()
    assert original.jobs in (db.folder / "terminal.log").read_text(encoding="utf8")


def test_transfer_terminal_record(tmp_path, capsys):
    db = Ledger(tmp_path)
    key = "b" * 32
    db.enqueue(key, "transfer", {"source": [0, 0, 1024]})
    db.record(key, "copying", {"bytes": 512, "bytes_per_second": 1024})
    terminal.render(db, "once")
    assert "512/1,024" in capsys.readouterr().out
    db.record(
        key,
        "complete",
        {"bytes": 1024},
        finish=True,
        event=("complete", "上传完成", "SHA-256 测试"),
    )
    watch.notify(db, kind="transfer")
    terminal.render(db, "wait")
    assert "上传完成" in capsys.readouterr().out
    assert db.events(kind="watch") == []


def test_default_empty_with_history(tmp_path, capsys):
    db = Ledger(tmp_path)
    terminal.render(db, "interactive")
    assert "当前没有正在运行" in capsys.readouterr().out
    key = "f" * 32
    watch.watch(db, key)
    db.record(
        key,
        "failed",
        {"returncode": 1},
        finish=True,
        event=("exit", "历史任务结束", "退出码 1"),
    )
    terminal.render(db, "interactive")
    text = capsys.readouterr().out
    assert "最近记录" in text and "当前没有正在运行" in text and "退出码 1" in text


def test_default_active_to_done(tmp_path, capsys, monkeypatch):
    db = Ledger(tmp_path)
    key = "2" * 32
    watch.watch(db, key, 15)
    db.record(key, "running", {"gpus": "0"})

    def finish(_):
        db.record(
            key,
            "succeeded",
            {"returncode": 0},
            finish=True,
            event=("exit", "训练进程正常结束", "退出码 0"),
        )

    monkeypatch.setattr(terminal, "is_running", lambda *_: True)
    monkeypatch.setattr(terminal.time, "sleep", finish)
    terminal.render(db, "interactive")
    text = capsys.readouterr().out
    assert (
        "未完成，请等待" in text
        and "训练中" in text
        and text.count("正常结束") == 1
        and "监看已结束" in text
    )


@pytest.mark.parametrize("mode", ["interactive", "wait"])
def test_wait_stale_worker(tmp_path, capsys, monkeypatch, mode):
    db = Ledger(tmp_path)
    watch.watch(db, "a" * 32)
    clock = [0]
    monkeypatch.setattr(terminal, "is_running", lambda *_: False)
    monkeypatch.setattr(terminal.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        terminal.time, "sleep", lambda _: clock.__setitem__(0, clock[0] + 2)
    )
    terminal.render(db, mode)
    text = capsys.readouterr().out
    assert (
        "后台进程未运行" in text and "实际状态待核实" in text and "正常结束" not in text
    )


@pytest.mark.parametrize("filtered", [False, True])
def test_monitor_pause_during_wait(tmp_path, capsys, monkeypatch, filtered):
    db = Ledger(tmp_path)
    key = "2" * 32
    watch.watch(db, key, 15)
    monkeypatch.setattr(terminal, "is_running", lambda *_: True)
    monkeypatch.setattr(terminal.time, "sleep", lambda _: db.suspend(key, "watch"))
    terminal.render(db, "interactive", key if filtered else "")
    text = capsys.readouterr().out
    assert text.count("停止监控") == 1 and "正常结束" not in text


def test_follow_from_idle(tmp_path, capsys, monkeypatch):
    db = Ledger(tmp_path)
    key = "3" * 32
    steps = iter(["idle", "running", "finished"])

    def advance(_):
        state = next(steps)
        if state == "idle":
            watch.watch(db, key)
            db.record(key, "running", {"gpus": "1"})
        elif state == "running":
            db.record(
                key,
                "succeeded",
                {"returncode": 0},
                finish=True,
                event=("exit", "训练进程正常结束", "退出码 0"),
            )
        else:
            raise KeyboardInterrupt

    monkeypatch.setattr(terminal, "is_running", lambda *_: True)
    monkeypatch.setattr(terminal.time, "sleep", advance)
    with pytest.raises(KeyboardInterrupt):
        terminal.render(db, "follow")
    text = capsys.readouterr().out
    assert text.count("正在等待新任务") == 2
    assert "未完成，请等待" in text and text.count("正常结束") == 1


def test_single_paused_transfer_after_previous_error(tmp_path, capsys):
    db = Ledger(tmp_path)
    key = "4" * 32
    params = {"source": [0, 0, 20], "direction": "pull", "remote_path": "runs/权重.pth"}
    db.enqueue(key, "transfer", params)
    db.record(
        key,
        "blocked",
        {"bytes": 10},
        finish=True,
        event=("blocked", "网络中断", "已有分块保留"),
    )
    db.enqueue(key, "transfer", params)
    db.suspend(key, "transfer")
    terminal.render(db, "interactive", key)
    text = capsys.readouterr().out
    assert "下载 权重.pth" in text and "50.0%" in text
    assert text.count("已暂停") == 1 and "没有活动的后台进程" in text


def test_stale_monitor_does_not_hide_live_transfer(tmp_path, capsys, monkeypatch):
    db = Ledger(tmp_path)
    watch.watch(db, "7" * 32)
    key = "8" * 32
    db.enqueue(key, "transfer", {"source": [0, 0, 5]})
    clock = [0]

    def advance(_):
        clock[0] += 2
        if clock[0] == 10:
            db.record(
                key,
                "complete",
                {"bytes": 5},
                finish=True,
                event=("complete", "上传完成", "校验一致"),
            )
        assert clock[0] <= 12

    monkeypatch.setattr(terminal, "is_running", lambda _, kind: kind == "transfer")
    monkeypatch.setattr(terminal.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(terminal.time, "sleep", advance)
    terminal.render(db, "interactive")
    text = capsys.readouterr().out
    assert text.count("训练监控后台进程未运行") == 1
    assert text.count("上传完成") == 1 and "实际状态待核实" in text
