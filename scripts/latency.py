"""Time real stdio calls with disposable local configuration and no SSH work."""

import argparse
import asyncio
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def measure(home, samples):
    config = home / "sshlab-mcp"
    config.mkdir()
    (config / "projects.toml").write_text(
        f"""[projects.demo]
local_root={json.dumps(home.as_posix())}
remote_root="/srv/demo"
python="/usr/bin/python3"
servers=["lab"]
""",
        encoding="utf8",
    )
    (config / "servers.toml").write_bytes(
        (ROOT / "examples/servers.example.toml").read_bytes()
    )
    params = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-B", "-X", "utf8", str(ROOT / "src/launch.py")],
        cwd=str(home),
        env={
            "CODEX_HOME": str(home),
            "SSHLAB_MCP_CALL_LOG_PATH": str(home / "calls.jsonl"),
        },
    )
    start = time.perf_counter()
    async with (
        stdio_client(params) as (reader, writer),
        ClientSession(reader, writer) as client,
    ):
        await client.initialize()
        print("startup ms", round((time.perf_counter() - start) * 1000, 2))
        assert len((await client.list_tools()).tools) == 48
        print("through list_tools ms", round((time.perf_counter() - start) * 1000, 2))
        probes = {
            "workspace_status": {"source": "cache"},
            "job_list": {"source": "cache"},
            "transfer_status": {},
            "server_overview": {"sections": ["jobs", "transfers", "monitor"]},
        }
        timings = {k: [] for k in probes}
        for i in range(samples + 3):
            for op, extra in probes.items():
                t = time.perf_counter()
                result = await client.call_tool(
                    op, dict(project_id="demo", server_id="lab", **extra)
                )
                dt = 1000 * (time.perf_counter() - t)
                if i == 0 and op == "workspace_status":
                    print(
                        "through first cache read ms",
                        round((time.perf_counter() - start) * 1000, 2),
                    )
                body = result.structuredContent
                assert (
                    not result.isError
                    and body["source"] == "cache"
                    and not body.get("journal_warning")
                )
                assert body["project_id"] == "demo" and body["server_id"] == "lab"
                if i >= 3:
                    timings[op].append(dt)
        for op, values in timings.items():
            print(
                op,
                "n",
                samples,
                "median ms",
                round(statistics.median(values), 2),
                "p95 ms",
                round(sorted(values)[(95 * samples - 1) // 100], 2),
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=30)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("samples must be positive")
    with tempfile.TemporaryDirectory(prefix="sshlab-mcp-latency-") as directory:
        asyncio.run(measure(Path(directory).resolve(), args.samples))
