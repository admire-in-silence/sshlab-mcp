"""Offline checks of the global registry, real CLI configuration and project isolation."""

import asyncio
import json
import sys
import tomllib
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import background
import bulk
import cli
import connections
import indexing
import ledger
import profiles
import projects
import register
import responses
import server
import transfers
import transport
from test_protocol import PipeEndpoint

ROOT = Path(__file__).resolve().parents[1]


def write_projects(specs):
    lines = []
    for key, spec in specs.items():
        lines.append(f"[projects.{key}]")
        for k, v in spec.items():
            if k not in {"groups", "targets"}:
                lines.append(f"{k} = {json.dumps(v)}")
        if "groups" in spec:
            lines.append(f"[projects.{key}.groups]")
            for name, pair in spec["groups"].items():
                lines.append(f"{name} = {json.dumps(pair)}")
        for alias, settings in spec.get("targets", {}).items():
            lines.append(f"[projects.{key}.targets.{alias}]")
            for field, value in settings.items():
                lines.append(f"{field} = {json.dumps(value)}")
    projects.REGISTRY.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return projects.catalog()


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(connections, "_clients", {})
    monkeypatch.setattr(background, "_recovered", set())
    profiles.CONFIG.write_bytes((ROOT / "examples/servers.example.toml").read_bytes())
    alpha = tmp_path / "项目 甲"
    beta = alpha / "beta"
    beta.mkdir(parents=True)
    base = {
        "remote_root": "/srv/shared",
        "python": "/usr/bin/python3",
        "servers": ["lab", "review"],
    }
    specs = {
        "alpha": dict(
            base,
            local_root=alpha.as_posix(),
            permissions=list(projects.CAPABILITIES),
            groups={"backend": [".", "src"]},
        ),
        "beta": dict(base, local_root=beta.as_posix(), groups={"api": [".", "."]}),
    }
    write_projects(specs)
    yield specs
    connections.close()


def test_discovery_is_longest_explicit_and_fail_closed(catalog, tmp_path):
    items = projects.catalog()
    assert projects.choose(items, cwd=items["beta"].local / "sub").id == "beta"
    assert projects.choose(items, "alpha", items["beta"].local).id == "alpha"
    assert projects.choose(items, cwd=tmp_path) is None
    with pytest.raises(projects.ProjectError):
        projects.require(projects.choose(items, cwd=tmp_path))
    with pytest.raises(projects.ProjectError):
        projects.choose(items, "missing", items["alpha"].local)
    assert set(projects.listing()["projects"][0]) == {"project_id", "name"}
    with projects.bind(items["alpha"]):
        assert projects.current().id == "alpha"
        with projects.bind(items["beta"]):
            assert projects.current().id == "beta"
        assert projects.current().id == "alpha"
        projects.REGISTRY.write_bytes(b"[broken")
        with pytest.raises(projects.ProjectError):
            profiles.select()
        projects.REGISTRY.unlink()
        assert projects.catalog() == {}
        with pytest.raises(projects.ProjectError):
            profiles.select()


def test_offline_project_does_not_block_others(catalog, tmp_path):
    catalog["beta"]["local_root"] = (tmp_path / "unmounted").as_posix()
    items = write_projects(catalog)
    assert projects.require(items["alpha"]) == items["alpha"]
    with pytest.raises(projects.ProjectError):
        projects.require(items["beta"])
    catalog["beta"]["local_root"] = catalog["alpha"]["local_root"]
    with pytest.raises(projects.ProjectError):
        write_projects(catalog)


def test_scopes_and_job_numbers_are_independent_even_with_shared_remote_root(catalog):
    key = "b" * 32
    clients = []
    for name in ("alpha", "beta"):
        with projects.bind(projects.catalog()[name]):
            client = connections.session()
            clients.append(client)
            db = ledger.Ledger(profile=client.profile)
            assert db.path.parent.parent.parent == projects.current().state
            db.enqueue(key, "watch", {"tag": name})
            db.suspend(key, "watch")
            assert all(
                str(projects.current().local).encode() not in payload
                for payload in transport.worker_sources(client.profile)
            )
    first, second = clients
    assert first is not second
    a, b = first.profile, second.profile
    assert a.target == b.target and a.scope != b.scope and a.jobs != b.jobs
    assert ledger.directory(a) != ledger.directory(b)
    assert ledger.Ledger(profile=a).get(key)["params"] == {"tag": "alpha"}
    assert ledger.Ledger(profile=b).get(key)["params"] == {"tag": "beta"}
    with projects.bind(a.project):
        with pytest.raises(profiles.ProfileError):
            profiles.select(b.alias, b.scope)
        with pytest.raises(projects.ProjectError):
            background.recover_once(b.project)
        with pytest.raises(projects.ProjectError):
            indexing.ensure(ledger.Ledger(profile=b))


def test_default_permissions_and_per_server_overrides(catalog):
    catalog["alpha"]["targets"] = {
        "lab": {
            "remote_root": "/root/demo",
            "python": "/opt/bin/python3.11",
            "permissions": ["READ", "INDEX", "SYNC"],
        }
    }
    items = write_projects(catalog)
    with projects.bind(items["alpha"]):
        lab = profiles.select()
        assert (lab.root, lab.python) == ("/root/demo", "/opt/bin/python3.11")
        assert set(lab.permissions) == {"READ", "INDEX", "SYNC"}
        assert set(profiles.select("review").permissions) == {"READ", "INDEX"}
    with projects.bind(items["beta"]):
        p = profiles.select()
        assert set(p.permissions) == {"READ", "INDEX"}
        for tool, kw in [
            ("job_start", {}),
            ("job_stop", {}),
            ("sync_apply", {}),
            ("transfer_preview", {"direction": "pull"}),
            ("transfer_start", {"direction": "push"}),
            ("fetch_result", {}),
        ]:
            with pytest.raises(profiles.ProfileError):
                responses.authorize(p, tool, kw)
        assert lab.target == p.target
    catalog["beta"]["targets"] = {"lab": {"permissions": ["EXECUTE"]}}
    with pytest.raises(projects.ProjectError):
        write_projects(catalog)


def test_project_server_selection_does_not_change_global(catalog):
    original = profiles.CONFIG.read_bytes()
    catalog["beta"]["servers"] = ["review"]
    items = write_projects(catalog)
    with projects.bind(items["beta"]):
        assert profiles.select().alias == "review"
        with pytest.raises(profiles.ProfileError):
            profiles.select("lab")
    with projects.bind(items["alpha"]):
        assert profiles.select().alias == "lab"
    assert profiles.CONFIG.read_bytes() == original


@pytest.mark.parametrize(
    "field,value",
    [
        ("remote_root", "/"),
        ("remote_root", "/etc/config"),
        ("remote_root", "/a/../b"),
        ("python", "/bin/sh"),
        ("local_root", "../outside"),
        ("permissions", ["ROOT"]),
        ("groups", {"datasets": [".", "src"]}),
        ("groups", {"main": [".", "envs"]}),
        ("groups", {"main": ["../a", "src"]}),
        ("extensions", [".pem"]),
        ("uploads", "runs"),
        ("uploads", "../upload"),
        ("uploads", "envs/x"),
        ("runs", "src"),
        ("search_python_only", "outside/data"),
        ("external_inputs", ["not/absolute.zip"]),
    ],
)
def test_project_validation(catalog, field, value):
    with pytest.raises(projects.ProjectError):
        projects.parse("alpha", {**catalog["alpha"], field: value})


def test_project_add_local_only_and_no_replace(catalog, tmp_path, monkeypatch):
    fresh = tmp_path / "新项目"
    fresh.mkdir()
    monkeypatch.chdir(fresh)
    argv = [
        "project-add",
        "demo",
        "--root",
        "/var/projects/demo",
        "--python",
        "/usr/bin/python3",
        "--server",
        "lab",
    ]
    cli.main(argv)
    items = projects.catalog()
    assert items["demo"].local == fresh and items["demo"].groups == {
        "src": (".", "src")
    }
    assert set(items["demo"].permissions) == {"READ", "INDEX"}
    original = projects.REGISTRY.read_bytes()
    with pytest.raises(SystemExit):
        cli.main(argv)
    assert projects.REGISTRY.read_bytes() == original


def test_register_preserves_user_settings_and_only_backs_up_once(tmp_path):
    config = tmp_path / "config.toml"
    backup = tmp_path / "backups"
    old = b'\xef\xbb\xbf# keep\r\n[features]\r\nexisting = true\r\n[mcp_servers.other]\r\ncommand = "other"'
    config.write_bytes(old)
    register.install(config, ROOT, backup)
    assert config.read_bytes().startswith(old)
    saved = tomllib.loads(config.read_text(encoding="utf-8-sig"))
    assert saved["mcp_servers"]["sshlab_mcp"] == register.registration(ROOT)
    assert (
        saved["features"]["existing"]
        and saved["mcp_servers"]["other"]["command"] == "other"
    )
    entry = saved["mcp_servers"]["sshlab_mcp"]
    assert "cwd" not in entry
    assert Path(entry["command"]) == ROOT / ".venv/Scripts/python.exe"
    assert entry["args"] == [
        "-I",
        "-B",
        "-X",
        "utf8",
        (ROOT / "src/launch.py").as_posix(),
    ]
    assert (
        len(list(backup.iterdir())) == 1 and next(backup.iterdir()).read_bytes() == old
    )
    current = config.read_bytes()
    register.install(config, ROOT, backup)
    assert current == config.read_bytes() and len(list(backup.iterdir())) == 1
    conflict = b'[mcp_servers.sshlab_mcp]\ncommand = "keep"\n'
    config.write_bytes(conflict)
    with pytest.raises(ValueError):
        register.install(config, ROOT, backup)
    assert config.read_bytes() == conflict and len(list(backup.iterdir())) == 1


def test_group_root_sync_snapshot_and_read_only_data(catalog, tmp_path):
    catalog["alpha"].update(
        groups={"backend": [".", "."]},
        datasets="corpus",
        runs="jobs",
        uploads="incoming",
        results="reports",
    )
    project = write_projects(catalog)["alpha"]
    remote = tmp_path / "worker"
    remote.mkdir()
    with projects.bind(project):
        ssh = PipeEndpoint(remote)
        try:
            names = ["train.py", "app/train.py", "web/component.ts", "static/main.js"]
            for name in names:
                file = project.local / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(b"pass\n")
            original = server.plan(ssh, "backend", names, "push")
            assert all(row["action"] == "create" for row in original["files"])
            import base64

            for file in names:
                ssh.call(
                    "put",
                    path=file,
                    expected=None,
                    content=base64.b64encode(b"pass\n").decode(),
                )
            assert all(
                row["action"] == "same"
                for row in server.plan(ssh, "backend", names, "push")["files"]
            )
            for path in (
                "corpus/ignore.py",
                "incoming/skip.py",
                "jobs/output.py",
                "node_modules/module.py",
            ):
                hidden = remote / path
                hidden.parent.mkdir(parents=True, exist_ok=True)
                hidden.touch()
                with pytest.raises(ValueError):
                    server.plan(ssh, "backend", [path], "pull")
                with pytest.raises(ValueError):
                    ssh.call("hash", paths=[path])
            snapshot = ssh.call("snapshot", script="train.py", config="", manifest="")
            assert set(snapshot["paths"]) == {"train.py", "app/train.py"}
            db = ledger.Ledger(profile=ssh.profile)
            assert indexing.refresh(db, ssh, "backend")["complete"]
            with db.db() as c:
                listed = {
                    r[0]
                    for r in c.execute(
                        "SELECT relative_path FROM file_index WHERE file_type='file'"
                    )
                }
                assert set(names) == listed
            with pytest.raises(ValueError):
                server.plan(ssh, "backend", ["reports/model.py"], "pull")
        finally:
            ssh.close()


def test_preview_is_bound_to_project_and_config(catalog, monkeypatch):
    catalog["beta"].update(
        permissions=list(projects.CAPABILITIES), groups={"backend": [".", "src"]}
    )
    items = write_projects(catalog)

    def stub(op, **kw):
        if op == "hash":
            return {p: None for p in kw["paths"]}
        assert op == "bulk" and kw["action"] == "stat"
        return {"stamp": None, "free": 100000}

    ids = []
    for p in items.values():
        (p.local / "train.py").write_bytes(b"pass")
        (p.local / "data").mkdir()
        (p.local / "data/test.zip").write_bytes(b"same")
        with projects.bind(p):
            ssh = connections.session()
            monkeypatch.setattr(ssh, "call", stub)
            ids.append(
                (
                    server.sync_preview("backend", ["train.py"])["preview"],
                    transfers.preview(ssh, "data/test.zip", "uploads/test.zip", "push")[
                        "transfer_id"
                    ],
                )
            )
    assert ids[0][0] != ids[1][0] and ids[0][1] != ids[1][1]
    with projects.bind(items["beta"]):
        with pytest.raises(ValueError, match="Preview again"):
            server.sync_apply("backend", ["train.py"], ids[0][0])
        with pytest.raises(ValueError, match="Preview again"):
            transfers.enqueue(
                ledger.Ledger(),
                connections.session(),
                "data/test.zip",
                "uploads/test.zip",
                "push",
                ids[0][1],
            )
        old = connections.session()
    catalog["beta"]["groups"] = {"backend": [".", "backend"]}
    other = write_projects(catalog)["beta"]
    with projects.bind(items["beta"]), pytest.raises(projects.ProjectError):
        connections.session()
    with projects.bind(other):
        current = connections.session()
        assert current is not old
        monkeypatch.setattr(current, "call", stub)
        with pytest.raises(ValueError, match="Preview again"):
            server.sync_apply("backend", ["train.py"], ids[1][0])


def test_custom_transfer_paths_and_policy_recheck(catalog, tmp_path):
    catalog["alpha"].update(
        local_files=["models"],
        results="saved",
        uploads="incoming",
        downloads=["incoming"],
    )
    alpha = write_projects(catalog)["alpha"]
    remote = tmp_path / "host"
    remote.mkdir()
    with projects.bind(alpha):
        ssh = PipeEndpoint(remote)
        db = ledger.Ledger(profile=ssh.profile)
        try:
            (alpha.local / "models").mkdir()
            (alpha.local / "models/x.pth").write_bytes(b"parameters")
            with pytest.raises(ValueError):
                bulk.checked_path(alpha.local, "weights/a.bin", "local", False)
            with pytest.raises(ValueError):
                bulk.checked_path(remote, "uploads/a.bin", "remote", True)
            with pytest.raises(ValueError):
                bulk.checked_path(remote, "incoming/a.exe", "remote", True)
            args = {
                "local_path": "models/x.pth",
                "remote_path": "incoming/x.pth",
                "direction": "push",
            }
            req = transfers.preview(ssh, **args)
            row = transfers.enqueue(db, ssh, transfer_id=req["transfer_id"], **args)
            transfers.run(db, ssh, row)
            assert (remote / "incoming/x.pth").read_bytes() == b"parameters"
            args.update(local_path="saved/x.pth", direction="pull")
            req = transfers.preview(ssh, **args)
            row = transfers.enqueue(db, ssh, transfer_id=req["transfer_id"], **args)
            transfers.run(db, ssh, row)
            assert (alpha.local / "saved/x.pth").read_bytes() == b"parameters"
            assert transfers.verify(db, ssh, row["id"])["verified"]
            (alpha.local / "saved/x.pth").write_bytes(b"original")
            args.update(replace=True)
            req = transfers.preview(ssh, **args)
            row = transfers.enqueue(db, ssh, transfer_id=req["transfer_id"], **args)
        finally:
            ssh.close()
    catalog["alpha"].update(results="new", local_files=["saved", "models"])
    changed = write_projects(catalog)["alpha"]
    with projects.bind(changed):
        ssh = PipeEndpoint(remote)
        with pytest.raises(ValueError, match="configured results"):
            transfers.run(ledger.Ledger(profile=ssh.profile), ssh, row)
        assert not ssh.process
        assert (alpha.local / "saved/x.pth").read_bytes() == b"original"


def test_workspace_refresh_after_mapping_change(catalog):
    initial = projects.catalog()["alpha"]
    with projects.bind(initial):
        db = ledger.Ledger()
        indexing.configure(db, "personal", "handpicked", rules={"max_depth": 2})
        indexing.configure(db, "backend", rules={"max_files": 23}, notify=False)
        indexing.point(db, {"entry": ["src/entry.py", "file", 4, 2, 2, "1", "2", 1]})
        indexing.point(
            db, {"entry": ["handpicked/one.py", "file", 4, 2, 2, "1", "2", 1]}
        )
        indexing.configure(db, "backend", enabled=False)
        assert indexing.workspace(db, "backend", False)["entries"] == 1
        with db.write() as c:
            c.execute(
                "INSERT INTO scan_state(scan_id,workspace_id,scan_scope,scan_status,cursor) VALUES('old','backend','src','partial','cursor')"
            )
            c.execute(
                "INSERT INTO file_changes(workspace_id,kind,path,created,notify) VALUES('backend','MODIFIED','src/entry.py',1,1)"
            )
            c.execute("INSERT INTO experiments(experiment_id) VALUES('saved')")
        db.enqueue("f" * 32, "watch", {})
        db.enqueue("c" * 32, "transfer", {})
        original_db = db.path
    catalog["alpha"]["groups"].update(backend=[".", "lib"], second=["web", "web"])
    change = write_projects(catalog)["alpha"]
    with projects.bind(change):
        db = ledger.Ledger()
        assert original_db == db.path
        w = indexing.workspace(db, "backend", False)
        assert (
            w["root"] == "lib"
            and w["entries"] == 0
            and not w["enabled"]
            and not w["notify"]
        )
        assert w["rules"]["max_files"] == 23 and w["resume_cursor"] is None
        assert indexing.workspace(db, "personal")["entries"] == 1
        assert indexing.workspace(db, "second")["root"] == "web"
        assert db.pending("watch") and db.pending("transfer")
        with db.db() as c:
            assert c.execute("SELECT count(*) FROM scan_state").fetchone()[0] == 0
            assert (
                c.execute("SELECT experiment_id FROM experiments").fetchone()[0]
                == "saved"
            )
    del catalog["alpha"]["groups"]["backend"]
    with projects.bind(write_projects(catalog)["alpha"]):
        db = ledger.Ledger()
        assert "backend" not in {r["workspace_id"] for r in indexing.listing(db)}
        assert indexing.changes(db, "backend")[0]["path"] == "src/entry.py"
        assert db.integrity()
    catalog["alpha"]["groups"]["personal"] = [".", "other"]
    with (
        projects.bind(write_projects(catalog)["alpha"]),
        pytest.raises(ValueError, match="custom workspace"),
    ):
        indexing.listing(ledger.Ledger())
    del catalog["alpha"]["groups"]["personal"]
    catalog["alpha"]["groups"]["backend"] = [".", "lib"]
    with projects.bind(write_projects(catalog)["alpha"]):
        w = indexing.workspace(ledger.Ledger(), "backend", False)
        assert not w["enabled"] and not w["notify"]


def test_offline_parallel_stdio(catalog, tmp_path):
    items = projects.catalog()
    for project in items.values():
        with projects.bind(project):
            db = ledger.Ledger()
            indexing.ensure(db)
            db.enqueue("d" * 32, "watch", {"interval": 42})
    # Imported before starting the actual stdio loop to ensure accidental SSH or
    # any attempt to resume queues on another project's cache query fails.
    code = """
import sys,os
sys.path.insert(0,sys.argv[1])
import projects,transport,background
def deny(*a,**kw):
    raise AssertionError("unexpected network or background worker")
transport.connect=deny
background.recover=deny
import launch
sys.argv=sys.argv[:1]
launch.main()
"""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-IBu", "-X", "utf8", "-c", code, str(ROOT / "src")],
        cwd=str(tmp_path),
        env={"CODEX_HOME": str(tmp_path), "SSHLAB_MCP_CALL_LOG": "off"},
    )

    async def run():
        async with stdio_client(params) as (r, w), ClientSession(r, w) as client:
            await client.initialize()
            info = await client.call_tool("project_list", {})
            assert info.structuredContent["project_id"] == ""
            assert (await client.call_tool("workspace_status", {})).isError

            async def query(name):
                response = await client.call_tool(
                    "workspace_status",
                    {"project_id": name, "server_id": "lab", "source": "cache"},
                )
                assert not response.isError
                data = response.structuredContent
                assert data["project_id"] == name and data["server_id"] == "lab"
                assert set(data["workspaces"]) == set(items[name].defaults)

            await asyncio.gather(*(query(name) for name in ("alpha", "beta") * 7))
            assert (await client.call_tool("project_list", {})).structuredContent[
                "project_id"
            ] == ""

    asyncio.run(run())


def test_revoked_upload_is_blocked_before_access(catalog, monkeypatch):
    alpha = projects.catalog()["alpha"]
    with projects.bind(alpha):
        db = ledger.Ledger()
        row = db.enqueue(
            "a" * 32,
            "transfer",
            {"direction": "push", "source": [1, 2, 42], "remote_path": "uploads/a.zip"},
        )
        profiles.CONFIG.write_text(
            profiles.CONFIG.read_text("utf8").replace('"UPLOAD", ', ""), encoding="utf8"
        )

        def unexpected(*a, **kw):
            pytest.fail("queued upload cannot continue after revocation")

        monkeypatch.setattr(transfers, "run", unexpected)
        background.process(db, connections.session(), row)
        assert not db.pending("transfer")
        assert db.get(row["id"])["state"] == "blocked"
        assert len(db.events(waiting=True)) == 1


def test_recover_only_selected_project(catalog, monkeypatch):
    items = projects.catalog()
    started = []
    for project in items.values():
        with projects.bind(project):
            ledger.Ledger().enqueue("1" * 32, "watch", {"interval": 60})

    def observe(db, kind):
        if db.pending(kind):
            started.append((db.profile.project.id, db.profile.alias, kind))

    monkeypatch.setattr(background, "ensure", observe)
    with projects.bind(items["alpha"]):
        background.recover_once(items["alpha"])
        background.recover_once(items["alpha"])
    assert started == [("alpha", "lab", "watch")]
    with projects.bind(items["beta"]):
        background.recover_once(items["beta"])
    assert started[-1] == ("beta", "lab", "watch")


def test_legacy_marker_preserves_current_snapshot(catalog):
    with projects.bind(projects.catalog()["alpha"]):
        db = ledger.Ledger()
        indexing.point(db, {"entry": ["src/sample.py", "file", 4, 2, 2, "1", "2", 1]})
        with db.write() as c:
            c.execute("UPDATE settings SET value='1' WHERE key='defaults'")
        assert indexing.workspace(db, "backend")["entries"] == 1
        assert db.integrity()
