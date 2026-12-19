"""Offline regression checks for project selection, queue recovery and paging."""

import asyncio
import shutil
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import background
import configuration
import ledger
import profiles
import projects
import server

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def db():
    profiles.CONFIG.write_bytes((ROOT / "examples/servers.example.toml").read_bytes())
    return ledger.Ledger(profile=profiles.select("lab"))


@pytest.mark.parametrize("proxy", [False, True])
def test_launch_and_relative_registration(tmp_path, db, proxy):
    folder = tmp_path / "中文 项目"
    folder.mkdir()
    node = shutil.which("node")
    if proxy and node is None:
        pytest.skip("Node required for DSH proxy integration")
    entry = str(ROOT / "src/launch.py")
    params = StdioServerParameters(
        command=node if proxy else sys.executable,
        args=[str(ROOT / "dsh/sshlab-mcp/bootstrap.mjs")]
        if proxy
        else ["-IB", "-X", "utf8", entry],
        env={
            "CODEX_HOME": str(tmp_path),
            "SSHLAB_MCP_PYTHON": sys.executable,
            "SSHLAB_MCP_ENTRY": entry,
            "SSHLAB_MCP_CALL_LOG_PATH": str(tmp_path / "calls.jsonl"),
        },
        cwd=str(folder),
    )

    async def exercise():
        async with stdio_client(params) as (r, w), ClientSession(r, w) as client:
            await client.initialize()
            assert len((await client.list_tools()).tools) == 48
            assert (await client.call_tool("project_list", {})).structuredContent[
                "project_id"
            ] == "demo"
            added = await client.call_tool(
                "project_add",
                {
                    "new_project_id": "sub",
                    "local_root": ".",
                    "remote_root": "/srv/sub",
                    "python": "/usr/bin/python3",
                    "servers": ["lab"],
                },
            )
            assert added.structuredContent["local_root"] == folder.as_posix()
            assert (
                await client.call_tool("workspace_status", {"source": "cache"})
            ).structuredContent["project_id"] == "sub"

    asyncio.run(exercise())


def test_bridge_requires_absolute_paths():
    with pytest.raises(projects.ProjectError):
        configuration.project_directory(".", require_absolute=True)


def test_recovery_retries_only_failed_queues(db, monkeypatch):
    project = projects.current()
    clock = [100]
    calls = []
    db.enqueue("1" * 32, "watch", {"interval": 60})
    db.enqueue("2" * 32, "transfer", {})
    monkeypatch.setattr(background, "_recovered", set())
    monkeypatch.setattr(background, "_retries", {})
    monkeypatch.setattr(background.time, "monotonic", lambda: clock[0])
    load = profiles.load

    def unavailable():
        raise profiles.ProfileError("temporarily unavailable")

    def attempt(db, kind):
        calls.append(kind)
        return kind == "watch" or calls.count(kind) > 1

    monkeypatch.setattr(background, "ensure", attempt)
    monkeypatch.setattr(profiles, "load", unavailable)
    assert not background.recover_once(project)
    monkeypatch.setattr(profiles, "load", load)
    assert not background.recover_once(project) and not calls
    clock[0] += 1
    assert not background.recover_once(project)
    assert calls == ["watch", "transfer"]
    clock[0] += 2
    assert background.recover_once(project) and background.recover_once(project)
    assert calls == ["watch", "transfer", "transfer"]


def test_undelivered_notification_retried_without_active_work(db, monkeypatch):
    key = "e" * 32
    db.enqueue(key, "watch", {"interval": 60})
    db.record(key, "succeeded", {}, finish=True, event=("ok", "done", "ok"))
    assert db.waiting("watch") and not db.pending("watch")
    assert not db.waiting("transfer")
    attempts = []

    def run(local, kind):
        attempts.append(kind)
        if len(attempts) == 1:
            return False
        local.delivered(local.events(waiting=True, kind=kind)[0]["seq"], "terminal_log")
        return True

    monkeypatch.setattr(background, "ensure", run)
    done = set()
    assert not background.recover(done)
    assert background.recover(done) and not db.waiting("watch")
    assert attempts == ["watch", "watch"]


@pytest.mark.parametrize("kind", ["transfer", "watch"])
def test_history_window_and_cursor(db, monkeypatch, kind):
    with db.write() as c:
        c.executemany(
            "INSERT INTO work(id,kind,params,active,state,detail,due,updated) VALUES(?,?,'{}',0,'complete','{}',0,1)",
            [(f"{i:032x}", kind) for i in range(10000)],
        )
        plan = c.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM work WHERE kind=? ORDER BY active DESC, updated DESC, id LIMIT 5",
            (kind,),
        )
        assert any("by_work_history" in row[3] for row in plan)
    unpack = ledger.unpack
    seen = []

    def observe(row):
        seen.append(row["id"])
        return unpack(row)

    monkeypatch.setattr(ledger, "unpack", observe)
    query = server.transfer_status if kind == "transfer" else server.monitor_status
    first = query(limit=5)
    second = query(limit=6, cursor=first["next_cursor"])
    assert first["total"] == second["total"] == 10000
    assert seen == [f"{i:032x}" for i in range(11)]
    with pytest.raises(ValueError, match="cursor"):
        query(cursor=first["next_cursor"], detail_level="full")
    with pytest.raises(RuntimeError), db.write() as c:
        c.execute("UPDATE work SET detail='{}' WHERE id=?", ("0" * 32,))
        raise RuntimeError
    assert query(limit=6, cursor=first["next_cursor"]) == second
    with db.write() as c:
        c.execute("UPDATE work SET detail=? WHERE id=?", ('{"bytes":2}', "0" * 32))
    with pytest.raises(ValueError, match="cursor"):
        query(cursor=first["next_cursor"])


def test_cached_jobs_and_experiments(db):
    with db.write() as c:
        for i in ("b", "a", "c"):
            c.execute(
                "INSERT INTO experiments(experiment_id,created_at) VALUES(?,2)", (i,)
            )
            c.execute(
                "INSERT INTO submissions(submission_id,created_at,task_status) VALUES(?,2,?)",
                (i, "RUNNING" if i != "c" else "REUSED"),
            )
            c.execute(
                "INSERT INTO experiment_artifacts(experiment_id,path) VALUES(?,'model')",
                (i,),
            )
        c.execute("DROP TRIGGER history_submissions_update")
    ledger.Ledger(profile=db.profile)
    jobs = server.job_list(source="cache", limit=1)
    experiments = server.experiment_list(artifact_path="model", limit=1)
    assert jobs["total"] == 2 and jobs["result"][0]["submission_id"] == "a"
    assert experiments["total"] == 3
    assert (
        server.experiment_list(
            artifact_path="model", cursor=experiments["next_cursor"]
        )["experiments"][0]["experiment_id"]
        == "b"
    )
    with db.write() as c:
        c.execute("UPDATE submissions SET task_status='FAILED' WHERE submission_id='b'")
        c.execute("DELETE FROM experiment_artifacts WHERE experiment_id='a'")
    with pytest.raises(ValueError, match="cursor"):
        server.job_list(source="cache", cursor=jobs["next_cursor"])
    with pytest.raises(ValueError, match="cursor"):
        server.experiment_list(artifact_path="model", cursor=experiments["next_cursor"])
    assert db.integrity()


def test_overview_and_timing_output(db, monkeypatch, capsys):
    import json

    db.enqueue("d" * 32, "watch", {"interval": 60})
    db.enqueue("e" * 32, "transfer", {})
    db.suspend("e" * 32, "transfer")
    with db.write() as c:
        c.execute(
            "INSERT INTO submissions(submission_id,task_status) VALUES ('hidden-name','FAILED')"
        )

    def forbidden(*args, **kwargs):
        pytest.fail("Summary must not read individual tasks")

    monkeypatch.setattr(ledger, "unpack", forbidden)
    monkeypatch.setenv("SSHLAB_MCP_TIMINGS", "1")

    async def run():
        args = {"sections": ["jobs", "transfers", "monitor"]}
        reply = await server.mcp.call_tool("server_overview", args)
        summary = reply.structuredContent["servers"][0]
        assert "indexed" not in summary
        assert (
            summary["jobs"]["failed"]
            == summary["transfers"]["paused"]
            == summary["monitor"]["active"]
            == 1
        )
        with pytest.raises(Exception, match="empty overview"):
            await server.mcp.call_tool("server_overview", {"sections": []})

    asyncio.run(run())
    out = capsys.readouterr()
    assert not out.out and "hidden-name" not in out.err
    records = [
        json.loads(line)["sshlab_timings"]
        for line in out.err.splitlines()
        if "sshlab_timings" in line
    ]
    assert [r["ok"] for r in records] == [True, False]
    assert (
        records[0]["response_bytes"] > 0
        and records[0]["total_ms"] >= records[0]["calllog_ms"]
    )
    assert records[0]["database_ms"] > 0 and records[0]["remote_ms"] == 0
    monkeypatch.delenv("SSHLAB_MCP_TIMINGS")
    assert not asyncio.run(server.mcp.call_tool("project_list", {})).isError
    assert "sshlab_timings" not in capsys.readouterr().err
