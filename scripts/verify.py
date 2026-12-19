"""Check global registration and MCP discovery. --live performs a read-only SSH probe."""

import argparse
import asyncio
import os
import sys
import tomllib
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import projects


async def verify(options):
    home = projects.HOME.parent
    here = ROOT / "src"
    if options.direct:
        command = sys.executable
        args = ["-I", "-B", "-X", "utf8", str(here / "launch.py")]
    else:
        cfg = tomllib.loads((home / "config.toml").read_text("utf-8-sig"))[
            "mcp_servers"
        ]["sshlab_mcp"]
        command, args = cfg["command"], cfg["args"]
        assert cfg.get("enabled", True)
        assert Path(command).resolve() == (ROOT / ".venv/Scripts/python.exe").resolve()
        assert Path(args[-1]).resolve() == here / "launch.py" and "-I" in args
        assert "cwd" not in cfg
    cwd = Path(options.cwd).resolve()
    params = StdioServerParameters(
        command=command,
        args=args,
        cwd=str(cwd),
        env={
            "CODEX_HOME": str(home),
            **{
                k: os.environ[k]
                for k in (
                    "SSHLAB_MCP_CALL_LOG",
                    "SSHLAB_MCP_CALL_LOG_PATH",
                    "SSHLAB_MCP_TIMINGS",
                )
                if k in os.environ
            },
        },
    )
    async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
        await session.initialize()
        tools = {t.name: t.inputSchema for t in (await session.list_tools()).tools}
        assert (
            len(tools) == 48
            and {
                "project_list",
                "server_list",
                "workspace_tree",
                "transfer_verify",
                "experiment_compare",
            }
            <= tools.keys()
        )
        assert all(
            {"project_id", "server_id"} <= v["properties"].keys()
            for v in tools.values()
        )
        assert all("password" not in v["properties"] for v in tools.values())
        print(f"MCP tools: {len(tools)}")

        async def call(name, **kw):
            result = await session.call_tool(name, kw)
            if result.isError or result.structuredContent is None:
                raise RuntimeError(f"{name} failed")
            return result.structuredContent

        current = await call("project_list")
        found = projects.choose(projects.catalog(), cwd=cwd)
        assert current["project_id"] == (found.id if found else "")
        print("Detected:", current["project_id"] or "unbound")
        if not found:
            denied = await session.call_tool("workspace_status", {"source": "cache"})
            assert denied.isError
            print("Unbound access refused")
        p = projects.choose(projects.catalog(), options.project, cwd)
        if p is None:
            if options.live or options.server:
                raise RuntimeError("Select --project")
            return
        selected = await call("project_list", project_id=p.id)
        assert selected["project_id"] == p.id and selected["primary"] == p.primary
        servers = await call("server_list", project_id=p.id)
        key = options.server or servers["active_server"]
        assert any(entry["server_id"] == key for entry in servers["servers"])
        req = {"server_id": key, "project_id": p.id}
        print("Selected:", p.id, key)
        diag = await call("server_diagnose", **req)
        assert (
            diag["integrity_ok"]
            and diag["source"] == "cache"
            and diag["project_id"] == p.id
        )
        status = await call("workspace_status", **req)
        assert status["source"] == "cache"
        print("SQLite: OK, indexed:", status["indexed"])
        if "INDEX" in p.target(key)[2] and any(
            "INDEX" in s.get("permissions", [])
            for s in servers["servers"]
            if s["server_id"] == key
        ):
            listing = await call(
                "workspace_list", **req, detail_level="detail", limit=500
            )
            print("Workspaces:", listing["total"])
        queue = await call("transfer_status", **req)
        print("Transfer records:", queue["total"])
        if not options.live:
            return
        live = await call("workspace_status", source="live", **req)
        assert (live.get("root"), live.get("python")) == p.target(key)[:2]
        assert live["source"] == "live"
        print(
            "SSH OK, correct root and interpreter. Visible GPUs:",
            len(live.get("gpu", [])),
        )
        if options.probe:
            preview = await call(
                "sync_preview", group=p.primary, paths=[options.probe], **req
            )
            assert preview["direction"] == "push"
            print("Read-only preview:", preview.get("unchanged", 0), "identical")
            diff = await call("sync_diff", group=p.primary, path=options.probe, **req)
            print("Normalized text equal:", diff["same_normalized_text"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--direct",
        action="store_true",
        help="Test local entry point before registration.",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Check actual SSH, interpreter and resources.",
    )
    parser.add_argument("--server", default="")
    parser.add_argument("--project", default="")
    parser.add_argument("--cwd", default=os.getcwd())
    parser.add_argument(
        "--probe",
        default="",
        help="Compare one explicit source file relative to the primary group.",
    )
    args = parser.parse_args()
    if args.probe and not args.live:
        parser.error("--probe requires --live")
    asyncio.run(verify(args))


if __name__ == "__main__":
    main()
