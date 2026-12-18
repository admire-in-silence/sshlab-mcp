"""Real MCP SDK and stdio subprocess against synthetic, strictly offline profiles."""

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import indexing
import ledger
import profiles

ROOT = Path(__file__).resolve().parents[1]


def test_mcp_session(tmp_path, monkeypatch):
    config = tmp_path / "sshlab-mcp" / "servers.toml"
    config.parent.mkdir(exist_ok=True)
    config.write_bytes((ROOT / "examples/servers.example.toml").read_bytes())
    monkeypatch.setattr(profiles, "CONFIG", config)
    db = ledger.Ledger(profile=profiles.select("review"))
    indexing.ensure(db)
    # The isolated process uses the same temporary local database. No real SSH connection.
    code = """
import sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import ledger,transport,server
def deny(*a,**kw):
    raise AssertionError('Unexpected network activity')
transport.connect=deny
server.mcp.run(transport='stdio')
"""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-IBu", "-X", "utf8", "-c", code, str(ROOT / "src")],
        cwd=str(tmp_path),
        env={
            "CODEX_HOME": str(tmp_path),
            "SSHLAB_MCP_TEXT_ONLY": "0",
            "SSHLAB_MCP_CALL_LOG": "off",
        },
    )

    async def run():
        async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            tools = (await s.list_tools()).tools
            assert len(tools) == 48 and all(
                {"server_id", "project_id"} <= t.inputSchema["properties"].keys()
                for t in tools
            )

            async def call(tool, alias="review", **kw):
                result = await s.call_tool(tool, {"server_id": alias, **kw})
                assert not result.isError, result.content[0].text
                item = result.structuredContent
                assert item["server_id"] == alias and item["source"] == "cache"
                assert len(result.content[0].text) < 300
                return item

            first = await call("workspace_list", limit=1)
            assert first["has_more"]
            second = await call("workspace_list", limit=1, cursor=first["next_cursor"])
            assert first["workspaces"] != second["workspaces"]
            assert not first.get("file_changes")
            with db.write() as c:
                c.execute(
                    "INSERT INTO file_changes(workspace_id,kind,path,created,notify) VALUES('mambair','MODIFIED','code/MambaIR/file.py',1,1)"
                )
            assert "file_changes" not in await call("workspace_status", alias="lab")
            summary = await call("server_diagnose")
            assert summary["file_changes"]["counts"] == {"MODIFIED": 1}
            assert "file_changes" not in await call("workspace_status")
            changes = await call("workspace_changes")
            assert (
                changes["changes"][0]["kind"] == "MODIFIED"
                and "file_changes" not in changes
            )
            assert (await call("workspace_tree", source="cache"))["complete"] is False
            draft = await call("experiment_create", name="临时本地实验")
            assert (
                await call(
                    "experiment_status",
                    source="live",
                    experiment_id=draft["experiment_id"],
                )
            )["experiment_status"] == "DRAFT"
            for name, arguments in [
                (
                    "job_start",
                    {"script": "code/MambaIR/train.py", "args": [], "gpus": "0"},
                ),
                ("sync_preview", {"group": "mambair", "paths": ["train.py"]}),
                (
                    "transfer_preview",
                    {
                        "direction": "push",
                        "local_path": "unused",
                        "remote_path": "unused",
                    },
                ),
            ]:
                result = await s.call_tool(name, {"server_id": "review", **arguments})
                assert result.isError and "权限" in result.content[0].text
            assert (await call("server_diagnose"))["integrity_ok"]

    asyncio.run(run())
    with db.db() as c:
        assert c.execute("SELECT count(*) FROM submissions").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM notification_state").fetchone()[0] == 1
        assert (
            json.loads(c.execute("SELECT metadata FROM experiments").fetchone()[0])[
                "paths"
            ]
            == []
        )
