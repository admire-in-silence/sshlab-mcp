"""Offline server isolation, configuration, migration, and worker tests."""

import json
import os
import shutil
import subprocess
import sys
import tomllib
import uuid
from pathlib import Path

import pytest

import background
import connections
import profiles
import projects
import server
import transfers
import watch
from cleanup_legacy import cleanup
from ledger import Ledger

A = profiles.Profile("gpu01", "alpha.invalid", 2222, "lab-user", "默认服务器")
B = profiles.Profile("gpu02", "beta.invalid", 22, "other-user", "第二台")
JOB = "c" * 32


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setattr(profiles, "CONFIG", tmp_path / "sshlab-mcp" / "servers.toml")
    global A, B
    A = profiles.Profile(A.alias, A.host, A.port, A.username, A.name)
    B = profiles.Profile(B.alias, B.host, B.port, B.username, B.name)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(connections, "_clients", {})
    profiles.register(A)
    profiles.register(B)
    return tmp_path


def test_listing_and_default(config):
    assert profiles.select() == A and profiles.select("gpu02") == B
    assert profiles.listing()["active_server"] == A.alias
    visible = json.dumps(server.server_list()) + repr(A)
    for private in [A.host, A.username, B.host, B.username, "password", str(A.port)]:
        assert private not in visible
    with pytest.raises(profiles.ProfileError):
        profiles.register(A)
    with pytest.raises(profiles.ProfileError):
        profiles.select("missing")
    assert "password" not in profiles.CONFIG.read_text(encoding="utf8")


def test_grouped_completion_burst(config, monkeypatch, capsys):
    import terminal

    a = Ledger(profile=A)
    b = Ledger(profile=B)
    for db in (a, b):
        for n in range(6):
            watch.watch(db, f"{n:032x}", 60)
    ticks = []

    def advance(_):
        assert not ticks
        ticks.append(True)
        for db in (a, b):
            for n in range(6):
                db.record(
                    f"{n:032x}",
                    "succeeded",
                    {"returncode": 0},
                    finish=True,
                    event=("exit", "完成", f"done-{db.profile.alias}-{n}"),
                )

    monkeypatch.setattr(terminal, "is_running", lambda *_: True)
    monkeypatch.setattr(terminal.time, "sleep", advance)
    terminal.grouped("wait")
    output = capsys.readouterr().out
    assert "12 个任务未完成" in output
    for p in (A, B):
        assert output.count(f"[{p.alias}]") == 2
        for n in range(6):
            assert output.count(f"done-{p.alias}-{n}") == 1
    assert profiles.select() == A


@pytest.mark.parametrize(
    "name", ["", "../other", "x/y", "UPPER", "a" * 33, "..", "gpu\na", "a:1", "-"]
)
def test_bad_alias(name):
    with pytest.raises(profiles.ProfileError):
        profiles.Profile(name, "lab.invalid", 22, "test")


def test_retarget(config):
    old = Ledger()
    watch.watch(old, JOB)
    profile = profiles.Profile(A.alias, "new.invalid", A.port, A.username)
    profiles.CONFIG.write_text(
        profiles.CONFIG.read_text(encoding="utf8").replace(A.host, profile.host),
        encoding="utf8",
    )
    assert profile.target != A.target
    assert profiles.select().scope == profile.scope
    with pytest.raises(profiles.ProfileError):
        background.main("watch", A.alias, A.scope)
    with pytest.raises(profiles.ProfileError):
        profiles.activate(A)
    assert Ledger().rows("watch") == []
    assert old.pending("watch")
    assert (
        profiles.Profile(A.alias, A.host, A.port, A.username, "new name").scope
        == A.scope
    )


def test_no_plaintext_and_fail_closed(config):
    original = profiles.CONFIG.read_bytes()
    profiles.CONFIG.write_bytes(original + b'password="dummy"\n')
    with pytest.raises(profiles.ProfileError):
        profiles.load()
    with pytest.raises(profiles.ProfileError):
        profiles.atomic_save(profiles.CONFIG, original, original)
    profiles.CONFIG.write_bytes(original.replace(b'"gpu01"', b'"missing"'))
    with pytest.raises(profiles.ProfileError):
        connections.session()
    profiles.CONFIG.unlink()
    with pytest.raises(profiles.ProfileError):
        connections.session()


def test_switch_validation_and_cache(config, monkeypatch):
    active = connections.session()
    other = connections.session(B.alias)
    assert active is not other and connections.session() is active
    calls = []

    def call(self, op):
        calls.append(self.profile.alias)
        assert op == "health"
        return {"root": "/unrelated", "python": self.profile.python}

    monkeypatch.setattr(connections.Workspace, "call", call)
    with pytest.raises(profiles.ProfileError):
        server.server_switch(B.alias)
    assert profiles.select() == A and calls == ["gpu02"]

    def health(self, op):
        return {"root": self.profile.root, "python": self.profile.python}

    monkeypatch.setattr(connections.Workspace, "call", health)
    assert server.server_test(B.alias)["switched"] is False and profiles.select() == A
    assert server.server_switch(B.alias)["switched"]
    assert connections.session() is other and connections.session(A.alias) is active
    assert active.profile == A
    assert server.workspace_status()["server_id"] == B.alias


def test_same_ids_isolated_db_logs_and_locks(config):
    first = Ledger(profile=A)
    second = Ledger(profile=B)
    assert first.folder != second.folder and A.jobs != B.jobs
    watch.watch(first, JOB, 15)
    watch.watch(second, JOB, 30)
    with background.exclusive(first, "watch") as acquired:
        assert acquired and background.alive(first, "watch")
        assert not background.alive(second, "watch")
    server.monitor_stop(JOB, server_id=B.alias)
    assert server.monitor_status(JOB)["tasks"][0]["active"]
    assert not server.monitor_status(JOB, B.alias)["tasks"][0]["active"]
    first.record(
        JOB, "succeeded", {"returncode": 0}, finish=True, event=("exit", "OK", "done")
    )
    watch.notify(first)
    assert not second.events() and not (second.folder / "terminal.log").exists()
    assert "[gpu01]" in (first.folder / "terminal.log").read_text(encoding="utf8")
    first.enqueue("a" * 32, "transfer", {})
    profiles.activate(B)
    assert server.transfer_status()["tasks"] == []
    with pytest.raises(ValueError):
        server.transfer_resume("a" * 32)
    assert len(server.transfer_status(server_id=A.alias)["tasks"]) == 1


def test_restore_all_active_workers(config, monkeypatch):
    watch.watch(Ledger(profile=A), JOB)
    Ledger(profile=B).enqueue("a" * 32, "transfer", {})
    calls = []

    def ensure(db, kind):
        if db.pending(kind):
            calls.append((db.profile.alias, kind))

    monkeypatch.setattr(background, "ensure", ensure)
    background.recover()
    assert calls == [(A.alias, "watch"), (B.alias, "transfer")]


def test_switch_mid_submission(config, monkeypatch):
    client = connections.session()

    def start(op, **kw):
        if op == "snapshot":
            return {"paths": [kw["script"]], "environment": {}}
        if op == "inspect":
            import hashlib

            return {
                kw["paths"][0]: {
                    "content": "",
                    "sha256": hashlib.sha256(b"").hexdigest(),
                }
            }
        assert op == "start"
        profiles.activate(B)
        return {"job_id": JOB}

    monkeypatch.setattr(client, "call", start)
    monkeypatch.setattr(background, "ensure", lambda db, kind: db.profile == A)
    result = server.job_start("tools/scripts/test.py", [], "0", submission_id=JOB)
    assert result["server_id"] == A.alias and result["monitoring"]
    assert not Ledger().pending("watch") and Ledger(profile=A).pending("watch")


def test_previews_bound_to_scope(config, monkeypatch):
    local = config / "05_代码/scripts/example.py"
    local.parent.mkdir(parents=True)
    local.write_text("pass", encoding="utf8")
    data = "04_数据/raw/t.zip"
    (config / data).parent.mkdir(parents=True)
    (config / data).write_bytes(b"test")

    def stub(op, **kw):
        if op == "hash":
            return {p: None for p in kw["paths"]}
        assert op == "bulk" and kw["action"] == "stat"
        return {"stamp": None, "free": 100000}

    for p in (A, B):
        monkeypatch.setattr(connections.session(p.alias), "call", stub)
    token = server.sync_preview("scripts", ["example.py"])["preview"]
    first = transfers.preview(
        connections.session(), data, "uploads/t.zip", "push", root=config
    )
    profiles.activate(B)
    with pytest.raises(ValueError, match="Preview again"):
        server.sync_apply("scripts", ["example.py"], token)
    second = transfers.preview(
        connections.session(), data, "uploads/t.zip", "push", root=config
    )
    assert first["transfer_id"] != second["transfer_id"]
    with pytest.raises(ValueError, match="Preview again"):
        transfers.enqueue(
            Ledger(),
            connections.session(),
            data,
            "uploads/t.zip",
            "push",
            first["transfer_id"],
            root=config,
        )
    row = Ledger(profile=A).enqueue(first["transfer_id"], "transfer", first["params"])
    with pytest.raises(ValueError, match="another server"):
        transfers.run(Ledger(profile=A), connections.session(), row, config)


def test_cli_selected_view(config):
    for p in (A, B):
        db = Ledger(profile=p)
        watch.watch(db, JOB)
        db.record(
            JOB,
            "succeeded",
            {},
            finish=True,
            event=("ok", "complete", p.alias + "-only"),
        )
    for filename in (
        "terminal.py",
        "projects.py",
        "project_rules.py",
        "timings.py",
        "cli.py",
        "profiles.py",
        "watch.py",
        "ledger.py",
        "schema.py",
    ):
        shutil.copy2(Path(__file__).resolve().parents[1] / "src" / filename, config)
    terminal = config / "cli.py"
    for p, q in [(A, B), (B, A)]:
        result = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                str(terminal),
                "--project",
                projects.current().id,
                "--server",
                p.alias,
                "--once",
            ],
            check=True,
            capture_output=True,
            encoding="utf8",
            timeout=10,
        )
        assert p.alias + "-only" in result.stdout and q.alias not in result.stdout
    assert profiles.select() == A


@pytest.mark.parametrize("mismatch", ["enabled", "host", "password", "none"])
def test_cleanup(config, monkeypatch, mismatch):
    monkeypatch.setattr(profiles, "password", lambda p: "dummy-value")
    old = config / "config.toml"
    args = [
        "dummy-tool",
        "--host",
        A.host,
        "--port",
        str(A.port),
        "--username",
        A.username,
        "--password",
        "dummy-value",
        "--keep",
        "1",
    ]
    if mismatch in {"host", "password"}:
        args[args.index("--" + mismatch) + 1] = "different"
    blob = (
        "# preserved\r\n[mcp_servers.ssh-server]\r\nenabled = "
        + str(mismatch == "enabled").lower()
        + "\r\nargs = "
        + json.dumps(args)
        + "\r\n[other]\r\nv = 1\r\n"
    ).encode()
    old.write_bytes(blob)
    if mismatch != "none":
        with pytest.raises(profiles.ProfileError):
            cleanup(A)
        assert old.read_bytes() == blob
    else:
        assert cleanup(A) and not cleanup(A)
        assert b"dummy-value" not in old.read_bytes() and old.read_bytes().startswith(
            b"# preserved\r\n"
        )
        assert tomllib.loads(old.read_text())["mcp_servers"]["ssh-server"]["args"] == [
            "dummy-tool",
            "--keep",
            "1",
        ]


@pytest.mark.skipif(os.name != "nt", reason="Windows Credential Manager")
def test_windows_roundtrip(config):
    p = profiles.Profile("tmp" + uuid.uuid4().hex[:16], "example.invalid", 22, "mock")
    api, _error = profiles.credential_api()
    with pytest.raises(profiles.ProfileError):
        profiles.password(p)
    secret = "测试! " + uuid.uuid4().hex
    profiles.save_password(p, secret)
    try:
        assert profiles.password(p) == secret
        with pytest.raises(profiles.ProfileError):
            profiles.save_password(p, "other")
        profiles.save_password(p, "changed", replace=True)
        assert profiles.password(p) == "changed"
        assert secret not in profiles.CONFIG.read_text(encoding="utf8")
    finally:
        api.CredDelete(p.target, api.CRED_TYPE_GENERIC, 0)


def test_isolated_cli_add_and_passwd(config):
    p = profiles.Profile(
        "test" + uuid.uuid4().hex[:16], "example.invalid", 2222, "other", "隔离测试"
    )
    api, _ = profiles.credential_api()
    cmd = [
        sys.executable,
        "-X",
        "utf8",
        str(Path(__file__).resolve().parents[1] / "src/manage.py"),
    ]
    secret = uuid.uuid4().hex + "% $中文"
    try:
        for action, data, expected in [
            ("add", f"{p.name}\n{p.host}\n{p.port}\n{p.username}\n{secret}\n", secret),
            ("passwd", secret + "!\n", secret + "!"),
        ]:
            proc = subprocess.run(
                [*cmd, action, p.alias],
                input=data,
                encoding="utf8",
                capture_output=True,
                timeout=8,
                check=True,
            )
            assert profiles.password(p) == expected and profiles.select(p.alias) == p
            assert secret not in proc.stdout + proc.stderr + profiles.CONFIG.read_text(
                encoding="utf8"
            )
            assert profiles.select() == A
    finally:
        api.CredDelete(p.target, api.CRED_TYPE_GENERIC, 0)
