"""Keep the published tool, schema and backup contracts aligned with the implementation."""

import ast
import contextlib
import json
import re
import sqlite3
from pathlib import Path

import pytest

import backup
import ledger
import profiles
import projects
import schema

ROOT = Path(__file__).resolve().parents[1]


def test_documented_api():
    source = ast.parse((ROOT / "src/server.py").read_text(encoding="utf8"))
    doc = (ROOT / "docs/API.md").read_text(encoding="utf8")
    signatures = {}
    for node in source.body:
        if isinstance(node, ast.FunctionDef) and any(
            ast.unparse(d) == "tool" for d in node.decorator_list
        ):
            args = node.args.args
            defaults = [None] * (
                len(args) - len(node.args.defaults)
            ) + node.args.defaults
            signatures[node.name] = ", ".join(
                a.arg + ("=" + json.dumps(ast.literal_eval(d)) if d else "")
                for a, d in zip(args, defaults)
            )
    assert len(signatures) == 48
    assert set(re.findall(r"^### `(\w+)`$", doc, re.MULTILINE)) == signatures.keys()
    for name, params in signatures.items():
        assert f'`{name}({params}, project_id="")`' in doc, name


def test_documented_tables(tmp_path):
    db = ledger.Ledger(tmp_path)
    doc = (ROOT / "docs/DATABASE.md").read_text(encoding="utf8")
    with db.db() as c:
        assert f"user_version={schema.VERSION}" in doc
        tables = {
            r[0]
            for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert set(re.findall(r"^### `(\w+)`$", doc, re.MULTILINE)) == tables
        for table in tables:
            fields = ", ".join(r[1] for r in c.execute(f"PRAGMA table_info({table})"))
            assert "`" + fields + "`" in doc, table


def test_local_links():
    for f in [
        *(ROOT / "docs").glob("*.md"),
        ROOT / "README.md",
    ]:
        doc = f.read_text(encoding="utf8")
        for link in re.findall(r"\]\(([^)]+)\)", doc):
            if not link.startswith(("https://", "http://", "#")):
                assert (f.parent / link.split("#")[0]).is_file(), (f.name, link)


def test_example_project_and_api_arguments(example_config):
    examples = projects.decode((ROOT / "examples/projects.example.toml").read_bytes())
    assert set(examples) == {"demo", "vision"}
    assert set(examples["demo"].permissions) == {"INDEX", "READ"}
    assert examples["vision"].target("review")[2] == ("INDEX", "READ")
    for p in examples.values():
        assert set(p.servers) <= example_config.keys()
    api = (ROOT / "docs/API.md").read_text("utf8")
    requests = [json.loads(x) for x in re.findall(r"```json\s+([^\n]+)", api)]
    assert len(requests) >= 4
    for req in requests:
        project = examples[req["project_id"]]
        assert req["server_id"] in project.servers
        if "workspace_id" in req:
            assert req["workspace_id"] in project.defaults
        if "group" in req:
            assert req["group"] in project.groups and "SYNC" in project.permissions
        if req.get("remote_path"):
            assert req["remote_path"].startswith(project.uploads + "/")
            assert req["local_path"].startswith(projects.paths(project.local_files))


@pytest.fixture
def example_config(tmp_path, monkeypatch):
    config = tmp_path / "settings" / "servers.toml"
    config.parent.mkdir()
    config.write_bytes((ROOT / "examples/servers.example.toml").read_bytes())
    monkeypatch.setattr(profiles, "CONFIG", config)
    active, entries = profiles.load()
    assert active == "lab" and entries["review"].permissions == ("INDEX", "READ")
    for line in config.read_text(encoding="utf8").splitlines():
        if line.startswith("# {"):
            assert json.loads(line[2:])["server_id"] in entries
    return entries


def test_online_backup_includes_wal(example_config):
    p = example_config["lab"]
    db = ledger.Ledger(profile=p)
    with db.db() as keep_open:
        keep_open.execute("SELECT * FROM work").fetchall()
        db.enqueue("b" * 32, "watch", {"interval": 300})
        assert db.path.with_name("tasks.sqlite3-wal").exists()
        key, result = backup.create(all_servers=True)
    assert result["review"]["absent"]
    assert not (
        projects.current().state / "servers" / example_config["review"].scope
    ).exists()
    directory = projects.current().state / "rollback" / key
    manifest = json.loads((directory / "manifest.json").read_text())
    saved = profiles.CONFIG.parent / "backups" / key / "servers.toml"
    saved_projects = saved.with_name("projects.toml")
    assert manifest["project_id"] == projects.current().id
    assert (
        backup.digest(saved_projects)
        == manifest["projects_sha256"]
        == backup.digest(projects.REGISTRY)
    )
    assert (
        backup.digest(saved)
        == manifest["config_sha256"]
        == backup.digest(profiles.CONFIG)
    )
    path = directory / p.scope / "tasks.sqlite3"
    assert backup.digest(path) == result[p.alias]["sha256"]
    db.suspend("b" * 32, "watch")
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as c:
        assert c.execute("SELECT active FROM work").fetchone() == (1,)
        assert c.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    with pytest.raises(FileExistsError):
        backup.snapshot(db.path, path)


def test_reject_unsafe_backup(example_config):
    db = ledger.Ledger(profile=example_config["lab"])
    with db.write() as c:
        c.execute("UPDATE servers SET scope='different'")
    with pytest.raises(ValueError, match="identity"):
        backup.create()
    assert not list(projects.current().state.rglob("manifest.json"))
    assert db.path.exists()
    with pytest.raises(profiles.ProfileError):
        backup.create("missing")


def test_reject_mixed_identities(example_config):
    db = ledger.Ledger(profile=example_config["lab"])
    with db.write() as c:
        c.execute("INSERT INTO servers(scope,server_id) VALUES('second','wrong')")
    with pytest.raises(ValueError, match="identity"):
        ledger.Ledger(profile=example_config["lab"])
