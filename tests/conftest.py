"""Keep every regression outside the user's registry and real SSH sessions."""

import json

import pytest

import profiles
import projects
import calllog


@pytest.fixture(autouse=True)
def isolated_project(tmp_path, monkeypatch):
    home = tmp_path / "sshlab-mcp"
    home.mkdir(exist_ok=True)
    (home / "logs").mkdir(exist_ok=True)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv(
        "SSHLAB_MCP_CALL_LOG_PATH", str(home / "logs" / "call-log.jsonl")
    )
    monkeypatch.setattr(projects, "HOME", home)
    monkeypatch.setattr(calllog, "_DEFAULT_LOG_DIR", home / "logs")
    monkeypatch.setattr(projects, "REGISTRY", home / "projects.toml")
    monkeypatch.setattr(projects, "START", tmp_path)
    monkeypatch.setattr(profiles, "CONFIG", home / "servers.toml")
    spec = """[projects.demo]
name = "演示项目"
local_root = """
    spec += (
        json.dumps(tmp_path.as_posix())
        + """
remote_root="/srv/demo"
python="/opt/venv/bin/python"
primary="mambair"
permissions=["INDEX","READ","UPLOAD","DOWNLOAD","EXECUTE","SYNC"]
search_python_only="code/MambaIR/basicsr/data"
train_entry="code/MambaIR/basicsr/train.py"
experiments="code/MambaIR/experiments"
datasets="datasets"
results="06_实验/remote_results"
local_files=["04_数据/raw","04_数据/processed","04_数据/upload_bundle","06_实验/runs","06_实验/remote_results","05_代码/baselines/MambaIR/experiments/pretrained_models"]
[projects.demo.groups]
mambair=["05_代码/baselines/MambaIR","code/MambaIR"]
scripts=["05_代码/scripts","tools/scripts"]
"""
    )
    projects.REGISTRY.write_text(spec, encoding="utf8")
    import transport

    def offline(*args, **kwargs):
        raise AssertionError("Network disabled in tests")

    monkeypatch.setattr(transport, "connect", offline)
    with projects.bind(projects.catalog()["demo"]):
        yield projects.current()
