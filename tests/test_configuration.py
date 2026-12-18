import asyncio
from pathlib import Path

import pytest

import configuration
import profiles
import projects

ROOT = Path(__file__).resolve().parents[1]


def write_servers(tmp_path):
    profiles.CONFIG.parent.mkdir(parents=True, exist_ok=True)
    profiles.CONFIG.write_text(
        'active_server = "lab"\n[servers.lab]\nname = "Lab"\nhost = "example.invalid"\nport = 22\nusername = "demo"\n',
        encoding="utf-8",
    )


def test_overview_and_client_config_are_local_and_safe(tmp_path):
    write_servers(tmp_path)
    data = configuration.overview()
    assert data["ok"] is True
    assert [row["server_id"] for row in data["servers"]] == ["lab"]
    assert data["servers"][0]["host"] == "example.invalid"
    assert data["servers"][0]["active"] is True
    assert data["projects"][0]["project_id"] == "demo"
    status = configuration.public_status()
    assert "host" not in status["servers"][0]
    assert "username" not in status["servers"][0]
    assert status["client"]["args"][0] == "-I"
    assert status["client"]["args"][-1].endswith("src/launch.py")
    snippet = configuration.client_config()
    assert snippet["mcpServers"]["sshlab_mcp"]["command"]
    assert "[mcp_servers.sshlab_mcp]" in snippet["codex_toml"]


def test_add_server_without_password_and_reject_duplicates(tmp_path):
    result = configuration.add_server(
        "gpu2", "gpu2.example.invalid", "alice", 2222, "GPU 2", ["INDEX", "READ"]
    )
    assert result["server_id"] == "gpu2"
    assert result["credential_configured"] is False
    assert "passwd gpu2" in result["hint"]
    data = configuration.overview()
    row = next(r for r in data["servers"] if r["server_id"] == "gpu2")
    assert row["host"] == "gpu2.example.invalid"
    assert row["permissions"] == ["INDEX", "READ"]
    with pytest.raises(profiles.ProfileError):
        configuration.add_server("gpu2", "other.example.invalid", "alice", 22)
    with pytest.raises(profiles.ProfileError):
        configuration.add_server("gpu3", "h", "u", 70000)


def test_add_project_and_reject_unknown_server(tmp_path):
    write_servers(tmp_path)
    local = tmp_path / "work" / "新项目"
    local.mkdir(parents=True)
    result = configuration.add_project(
        "newproj",
        local.as_posix(),
        "/srv/newproj",
        "/usr/bin/python3",
        ["lab"],
        permissions=["SYNC"],
    )
    assert result["project_id"] == "newproj"
    assert set(result["permissions"]) == {"READ", "INDEX", "SYNC"}
    assert projects.catalog()["newproj"].local == local.resolve()
    with pytest.raises(projects.ProjectError):
        configuration.add_project(
            "newproj", local.as_posix(), "/srv/newproj", "/usr/bin/python3", ["lab"]
        )
    with pytest.raises(projects.ProjectError):
        configuration.add_project(
            "other", local.as_posix(), "/srv/other", "/usr/bin/python3", ["missing"]
        )


def test_mcp_config_tools_need_no_selected_server(tmp_path):
    import server

    write_servers(tmp_path)
    local = tmp_path / "extra"
    local.mkdir()

    async def exercise():
        status = await server.mcp.call_tool("config_status", {})
        assert not status.isError
        assert status.structuredContent["source"] == "cache"
        assert status.structuredContent["servers"][0]["server_id"] == "lab"
        added = await server.mcp.call_tool(
            "server_add",
            {
                "alias": "newbox",
                "host": "newbox.example.invalid",
                "username": "user",
            },
        )
        assert not added.isError
        assert added.structuredContent["server_id"] == "newbox"
        project = await server.mcp.call_tool(
            "project_add",
            {
                "new_project_id": "extra",
                "local_root": local.as_posix(),
                "remote_root": "/srv/extra",
                "python": "/usr/bin/python3",
                "servers": ["lab"],
            },
        )
        assert not project.isError
        assert project.structuredContent["project_id"] == "extra"
        snippet = await server.mcp.call_tool("client_config", {})
        assert not snippet.isError
        assert snippet.structuredContent["server_name"] == "sshlab_mcp"

    asyncio.run(exercise())


def test_bridge_dispatch_never_returns_password(tmp_path):
    import dsh_bridge

    write_servers(tmp_path)
    data = dsh_bridge.dispatch("status", {})
    assert data["ok"] is True
    assert all("password" not in row for row in data["servers"])
