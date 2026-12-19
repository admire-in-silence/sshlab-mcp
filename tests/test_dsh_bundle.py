import json
import subprocess
from pathlib import Path

import pytest
import yaml

import register_dsh

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "dsh" / "sshlab-mcp"


def make_folder(tmp_path):
    folder = tmp_path / "项目 目录"
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "launch.py").write_text("", encoding="utf-8")
    executable = folder / ".venv" / "Scripts" / "python.exe"
    executable.parent.mkdir(parents=True)
    executable.write_text("", encoding="utf-8")
    return folder, executable


def test_write_pointer_records_paths_without_codex(tmp_path):
    folder, executable = make_folder(tmp_path)
    pointer = tmp_path / "home" / ".sshlab-mcp" / "dsh.json"
    result = register_dsh.write_pointer(folder, path=pointer)
    assert result == pointer
    assert json.loads(pointer.read_text(encoding="utf-8")) == {
        "python": executable.resolve().as_posix(),
        "entry": (folder / "src" / "launch.py").resolve().as_posix(),
    }


def test_package_ships_service_source_without_install_scripts():
    pkg = json.loads((TEMPLATE / "package.json").read_text(encoding="utf-8"))
    assert "bootstrap.mjs" in pkg["files"]
    assert "runtime" in pkg["files"]
    assert "prepack" in pkg["scripts"]
    assert "postinstall" not in pkg["scripts"]
    assert (TEMPLATE / "bootstrap.mjs").is_file()
    assert (TEMPLATE / "prepare-runtime.mjs").is_file()


def test_bundle_exposes_log_terminal_toggle():
    host = (TEMPLATE / "index.js").read_text(encoding="utf-8")
    client = (TEMPLATE / "client.js").read_text(encoding="utf-8")
    assert "log_terminal_set" in host
    assert "mcp_log_terminal" in host
    assert "configEditor" in host
    assert "setLogTerminalEnabled" in client
    assert "MCP 日志终端" in client
    assert "{ global: true }" in host
    assert "tool/ptc-dispatch-start" in host
    assert "['cmd']" in host


def test_npm_template_reads_pointer_and_never_uses_codex():
    text = (TEMPLATE / "cordis.patch.yml").read_text(encoding="utf-8")
    assert ".sshlab-mcp" in text
    assert "dsh.json" in text
    assert "SSHLAB_MCP_PYTHON" in text
    assert "SSHLAB_MCP_ENTRY" in text
    assert ".codex" not in text
    yaml.compose(text)


def test_generate_writes_bundle_with_resolved_paths(tmp_path):
    folder, executable = make_folder(tmp_path)
    destination = tmp_path / "bundle"
    register_dsh.generate(TEMPLATE, folder, destination)
    rows = yaml.safe_load(
        (destination / "cordis.patch.yml").read_text(encoding="utf-8")
    )
    inserted = {row["id"]: row for row in rows[0]["insert"]}
    assert inserted["sshlab-mcp-dsh"] == {
        "id": "sshlab-mcp-dsh",
        "name": "sshlab-mcp-dsh",
        "config": {"mcpLogTerminal": False},
    }
    row = inserted["sshlab-mcp"]
    assert row["name"] == "@deepseek-ai/dsh-mcp-client"
    config = row["config"]
    assert config["serverName"] == "sshlab_mcp"
    assert config["transport"] == "stdio"
    assert config["command"] == executable.resolve().as_posix()
    assert config["args"] == [
        "-I",
        "-B",
        "-X",
        "utf8",
        (folder / "src" / "launch.py").resolve().as_posix(),
    ]
    assert config["toolLoading"] == "on-demand"
    assert config["toolCallTimeoutMs"] == 180000
    assert (destination / "package.json").read_bytes() == (
        TEMPLATE / "package.json"
    ).read_bytes()
    assert (destination / "locale" / "zh.json").is_file()
    assert (destination / "icon.svg").is_file()
    assert (destination / "index.js").is_file()
    assert (destination / "client.js").is_file()


def test_generate_accepts_custom_interpreter(tmp_path):
    folder, _ = make_folder(tmp_path)
    other = tmp_path / "custom python.exe"
    other.write_text("", encoding="utf-8")
    destination = tmp_path / "bundle"
    register_dsh.generate(TEMPLATE, folder, destination, python=other)
    rows = yaml.safe_load(
        (destination / "cordis.patch.yml").read_text(encoding="utf-8")
    )
    row = next(x for x in rows[0]["insert"] if x["id"] == "sshlab-mcp")
    config = row["config"]
    assert config["command"] == other.resolve().as_posix()
    assert config["args"][-1] == (folder / "src" / "launch.py").resolve().as_posix()


def test_generate_requires_interpreter(tmp_path):
    folder, executable = make_folder(tmp_path)
    executable.unlink()
    destination = tmp_path / "bundle"
    with pytest.raises(ValueError):
        register_dsh.generate(TEMPLATE, folder, destination)
    assert not destination.exists()


def test_install_uses_official_dsh_plugin_command(tmp_path):
    destination = tmp_path / "bundle"
    destination.mkdir()
    calls = []

    def runner(command, check):
        calls.append((command, check))
        return subprocess.CompletedProcess(command, 0)

    register_dsh.install(destination, "web", dsh="C:/tools/dsh.cmd", runner=runner)
    assert calls == [
        (
            [
                "C:/tools/dsh.cmd",
                "plugin",
                "--profile",
                "web",
                "add",
                str(destination.resolve()),
            ],
            False,
        )
    ]


def test_install_rejects_invalid_profile_and_failure(tmp_path):
    destination = tmp_path / "bundle"
    destination.mkdir()

    def failed(command, check):
        return subprocess.CompletedProcess(command, 1)

    with pytest.raises(ValueError):
        register_dsh.install(destination, "", dsh="dsh", runner=failed)
    with pytest.raises(ValueError):
        register_dsh.install(destination, "web", dsh="dsh", runner=failed)
