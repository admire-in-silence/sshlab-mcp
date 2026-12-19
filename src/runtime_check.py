"""Offline preflight for a newly installed DSH runtime."""

import asyncio
import os
import sys
import tempfile
from pathlib import Path


def main():
    here = Path(__file__).resolve().parent
    for filename in ("launch.py", "cli.py", "dsh_bridge.py"):
        if not (here / filename).is_file():
            raise FileNotFoundError(filename)
    sys.path.insert(0, str(here))
    os.chdir(here)
    with tempfile.TemporaryDirectory(prefix="sshlab-check-") as home:
        os.environ.update(CODEX_HOME=home, SSHLAB_MCP_CALL_LOG="off")
        import paramiko  # noqa: F401
        import yaml  # noqa: F401

        if os.name == "nt":
            import win32cred  # noqa: F401
            import win32event  # noqa: F401

        import server

        tools = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
        if len(tools) != 48 or not {"project_list", "server_overview"} <= tools:
            raise RuntimeError("Incomplete MCP tool registration")
        print(f"Runtime OK, {len(tools)} tools")


if __name__ == "__main__":
    main()
