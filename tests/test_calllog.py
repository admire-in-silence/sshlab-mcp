"""Exercise the local call journal and viewer without SSH or the user's logs."""

import asyncio
import json
import os
import re
import sys
import threading
import time as clock
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import calllog
import calllog_view
import projects

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "SSHLAB_MCP_CALL_LOG"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for suffix in (
        "",
        "_PATH",
        "_ARGS_MAX",
        "_RESULT_MAX",
        "_MAX_BYTES",
        "_RETENTION_DAYS",
        "_CLEANUP_HOURS",
    ):
        monkeypatch.delenv(PREFIX + suffix, raising=False)


def rows(path=None):
    return [
        json.loads(line)
        for line in (path or calllog.log_path()).read_bytes().splitlines()
    ]


def test_record_and_dynamic_location(tmp_path, monkeypatch):
    args = {"path": "中文.py", "limit": 4}
    data = {"text": "第一行\n第二行", "hits": [1, None, {"value": True}]}
    calllog.record(
        "read_file",
        args,
        data,
        session="abc",
        protocol="2025-06-18",
        project_id="demo",
        server_id="lab",
        duration_ms=27.4,
    )
    path = calllog.log_path()
    assert path.read_bytes().count(b"\n") == 1
    assert "中文".encode() in path.read_bytes()
    (row,) = rows(path)
    assert re.fullmatch("[0-9a-f]{32}", row.pop("event_id"))
    ts = row.pop("ts")
    assert ts > 0
    stamp = row.pop("time")
    parsed = datetime.fromisoformat(stamp)
    assert parsed.tzinfo is not None
    assert abs(parsed.timestamp() - ts) < 0.01
    assert row == {
        "tool": "read_file",
        "project_id": "demo",
        "server_id": "lab",
        "session": "abc",
        "protocol": "2025-06-18",
        "ok": True,
        "duration_ms": 27.4,
        "args": args,
        "result": data,
        "args_truncated": False,
        "result_truncated": False,
    }
    monkeypatch.setattr(projects, "HOME", tmp_path / "other")
    calllog.record("other", {})
    assert rows()[-1]["tool"] == "other"
    target = tmp_path / "覆盖" / "calls.txt"
    monkeypatch.setenv(PREFIX + "_PATH", str(target))
    calllog.record("override", {})
    assert rows(target)[0]["tool"] == "override"
    assert len(rows(path)) == 2


@pytest.mark.parametrize("off", ["0", "OFF", "False", " no ", "disable"])
def test_off_does_not_create_file(monkeypatch, off):
    monkeypatch.setenv(PREFIX, off)
    calllog.record("project_list", {})
    assert not calllog.log_path().exists()


def test_limits_and_invalid_values(monkeypatch):
    args, data = {"path": "目录" * 20}, {"text": "字符" * 80}
    monkeypatch.setenv(PREFIX + "_ARGS_MAX", "18")
    monkeypatch.setenv(PREFIX + "_RESULT_MAX", "20")
    calllog.record("read_file", args, data)
    (item,) = rows()
    for k, v, limit in [("args", args, 18), ("result", data, 20)]:
        encoded = json.dumps(v, ensure_ascii=False)
        assert item[k + "_truncated"] is True
        assert (
            item[k]
            == encoded[:limit] + f"\n...[truncated {len(encoded) - limit} chars]"
        )
    args = {"path": "中" * 18000}
    data = {"text": "文" * 66000}
    for value in ["bad", "-1", "0"]:
        for kind in ["ARGS", "RESULT"]:
            monkeypatch.setenv(PREFIX + "_" + kind + "_MAX", value)
        calllog.record("read_file", args, data)
    for item in rows()[1:3]:
        assert item["args_truncated"] and item["result_truncated"]
        assert item["args"].index("\n...") == 16384
        assert item["result"].index("\n...") == 65536
    assert rows()[-1]["result"] == data and rows()[-1]["args"] == args


def test_error_and_unwritable(monkeypatch, tmp_path, capsys):
    calllog.record("bad", {}, ok=False, error=ValueError("bad"))
    (item,) = rows()
    assert item["ok"] is False and item["error"] == "ValueError: bad"
    assert item["result"] is None
    message = "SSH authentication failed. Check the Windows credential."
    calllog.record("server_test", {}, ok=False, error=RuntimeError(message))
    assert rows()[-1]["error"] == "RuntimeError: " + message
    monkeypatch.setenv(PREFIX + "_PATH", str(tmp_path))
    calllog.record("skipped", {})
    monkeypatch.setenv(PREFIX + "_PATH", str(tmp_path / "calls"))
    monkeypatch.setattr(os, "write", lambda *_: 0)
    calllog.record("zero", {})
    assert capsys.readouterr() == ("", "")


def test_private_data_never_changes_originals(monkeypatch):
    secret = "NEVER_PERSIST_SAMPLE"
    args = {
        "args": ["--api-key", secret, "--token=" + secret, "--lr", "0.01"],
        "metadata": [{"Password": secret, "private_key": secret, "host": secret}],
    }
    result = {
        "rows": [
            {"field": "nested.access_token", "value": secret},
            {"headers": {"Authorization": secret, "Cookie": secret}},
            {"text": f"Authorization: Bearer {secret}\nnext"},
            {"diff": f"+ x = 'https://user:{secret}@local.example/abc'"},
            {
                "log": f"-----BEGIN OPENSSH PRIVATE KEY-----\n{secret}\n-----END OPENSSH PRIVATE KEY-----"
            },
            {"message": f"DB_PASSWORD = '{secret}'"},
            {"text": f'{{"api_key":"{secret}"}}'},
            {"cmd": f"run --private-key {secret}"},
            {"text": f"[servers.demo]\nanything={secret}"},
            {"path": "user/.ssh/config", "text": secret},
        ],
        "text": "普通内容",
    }
    before = json.dumps([args, result])
    calllog.record("demo", args, result)
    calllog.record("fail", {}, error=ValueError("token=" + secret), ok=False)
    for path in [
        "servers.toml",
        "cfg/projects.toml",
        ".env.local",
        "private.pem",
        "some/id_ed25519",
        "credentials.json",
        ".codex/config.toml",
    ]:
        calllog.record("read_file", {"path": path}, {"text": secret})
        calllog.record("compare_files", {"left": "a", "right": path}, {"diff": secret})
    monkeypatch.setenv(PREFIX + "_RESULT_MAX", "20")
    calllog.record("demo", {}, {"text": f"{secret}\npassword: foo"})
    assert secret not in calllog.log_path().read_text(encoding="utf8")
    assert json.dumps([args, result]) == before
    row = rows()[0]
    assert row["result"]["text"] == "普通内容"
    assert row["args"]["args"][-2:] == ["--lr", "0.01"]


def test_search_labels_and_ordinary_text_are_preserved():
    hit = {"key": "train.lr", "value": "1e-4", "path": "train.yml"}
    calllog.record(
        "search_config",
        {"query": "lr"},
        {
            "hits": [
                hit,
                {"key": "auth.password", "value": "sensitive"},
                {"name": "Authorization", "value": "sensitive"},
                {"field": "server.username", "value": "sensitive"},
            ]
        },
    )
    entry = rows()[0]
    assert entry["result"]["hits"][0] == hit
    assert "sensitive" not in str(entry)


def test_config_changes_and_command_lines():
    hidden = "DO_NOT_LOG_THIS_VALUE"
    change = {"name": "train.lr", "before": "1e-3", "after": "1e-4"}
    edits = [
        change,
        {"name": "db.password", "before": hidden, "after": hidden},
        {"name": "server.host", "before": hidden, "after": hidden},
    ]
    calllog.record("compare_configs", {}, {"changes": edits})
    calllog.record(
        "job_start",
        {"args": ["--auth", hidden, "--username", hidden, "-p", hidden]},
        {"command": ["--header", "Bearer", hidden, "--lr", "1"]},
    )
    for text in (
        f"ACCESS_KEY_ID={hidden}",
        f"client_secret_key: {hidden}",
        f"run --auth-token {hidden}",
        f"--api-key={hidden}",
        f"Authorization: Basic {hidden}",
        f"git -u {hidden}",
        f"服务器密码：{hidden}",
        f"ssh -i path {hidden}@example.invalid",
        f"setenv API_TOKEN {hidden}",
        f"select --user {hidden}",
    ):
        calllog.record("read_file", {}, {"text": text})
        calllog.record("failed", {}, ok=False, error=ValueError(text))
    calllog.record("job_status", {}, {"记录": [{"访问令牌": hidden}]})
    assert hidden not in calllog.log_path().read_text(encoding="utf8")
    assert rows()[0]["result"]["changes"][0] == change
    assert rows()[1]["result"]["command"][-2:] == ["--lr", "1"]


def test_zero_tail_skips_complete_history():
    history = b'{"tool":"cached"}\n' * 10000

    class ReadCounter(BytesIO):
        read_bytes = 0

        def read(self, *args):
            data = super().read(*args)
            self.read_bytes += len(data)
            return data

    stream = ReadCounter(history)
    entries, suffix = calllog_view._tail(stream, len(history), 0, "")
    assert not list(entries) and suffix == b""
    assert stream.read_bytes == 1


def test_recorder_failure_cannot_change_the_outcome(monkeypatch):
    import server

    attempted = []

    def fail(tool, *args, **kwargs):
        attempted.append((tool, kwargs["ok"]))
        raise RuntimeError("journal failed")

    monkeypatch.setattr(calllog, "record", fail)

    async def exercise():
        reply = await server.mcp.call_tool("project_list", {"project_id": "demo"})
        assert not reply.isError and reply.structuredContent["project_id"] == "demo"
        with pytest.raises(Exception, match="项目未登记"):
            await server.mcp.call_tool("project_list", {"project_id": "missing"})

    asyncio.run(exercise())
    assert attempted == [("project_list", True), ("project_list", False)]


@pytest.mark.parametrize("setting", ["off", "unwritable"])
def test_no_log_preserves_registered_tool(monkeypatch, tmp_path, setting):
    import server

    if setting == "off":
        monkeypatch.setenv(PREFIX, "off")
    else:
        monkeypatch.setenv(PREFIX + "_PATH", str(tmp_path))

    async def exercise():
        reply = await server.mcp.call_tool("project_list", {"project_id": "demo"})
        assert not reply.isError and reply.structuredContent["project_id"] == "demo"
        with pytest.raises(Exception, match="项目未登记"):
            await server.mcp.call_tool("project_list", {"project_id": "missing"})

    asyncio.run(exercise())
    assert not (calllog._DEFAULT_LOG_DIR / "call-log.jsonl").exists()


def test_threads_and_short_writes(monkeypatch):
    write = os.write
    monkeypatch.setattr(os, "write", lambda fd, data: write(fd, data[:71]))
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda i: calllog.record("test", {"i": i}, {"id": i}), range(64)))
    assert sorted((r["args"]["i"], r["result"]["id"]) for r in rows()) == [
        (i, i) for i in range(64)
    ]


def test_tail_filter_json_and_controls(monkeypatch, capsys):
    calllog.main([])
    assert "尚无记录" in capsys.readouterr().out
    for i in range(14):
        calllog.record(f"task_{i % 2}", {"序号": i}, {"text": "中文\n" + "好" * 25})
    path = calllog.log_path()
    with path.open("ab") as stream:
        stream.write(b"invalid\n\xff\n[]\n" + b'{"tool":"task_0"}')
    for chunk in (1, 13, 65536):
        monkeypatch.setattr(calllog_view, "_CHUNK", chunk)
        calllog.main(["--tool", "task_0", "-n", "2", "--json"])
        output = capsys.readouterr()
        assert "日志:" in output.err and "日志:" not in output.out
        assert [
            json.loads(line)["args"]["序号"] for line in output.out.splitlines()
        ] == [10, 12]
    calllog.main(["--json"])
    assert len(capsys.readouterr().out.splitlines()) == 10
    calllog.main(["--from-start", "--json"])
    assert len(capsys.readouterr().out.splitlines()) == 14
    calllog.main(["-n", "0", "--json"])
    assert not capsys.readouterr().out
    path.write_bytes(b"")
    calllog.record("read_file", {"note": "演示"}, "第一行\n第二行\x1b[31m")
    calllog.record("err", {}, error=ValueError("bad\x07"), ok=False)
    calllog.main([])
    text = capsys.readouterr().out
    assert "日志:" in text and "输入:" in text and "输出:" in text
    assert "第一行\n    第二行" in text and "演示" in text
    assert "ERROR" in text and "错误:" in text and "ValueError: bad" in text
    assert "\x1b" not in text and "\x07" not in text
    with pytest.raises(SystemExit) as failure:
        calllog.main(["-n", "-1"])
    assert failure.value.code == 2


def test_follow_partial_and_rotation(monkeypatch, capsys):
    path = calllog.log_path()
    monkeypatch.setattr(calllog_view, "_CHUNK", 7)
    sample = '{"tool":"watch","text":"中文"}\n'.encode()
    cut = sample.index("中".encode()) + 1

    def steps():
        path.write_bytes(sample[:cut])
        yield
        with path.open("ab") as stream:
            stream.write(sample[cut:] + b"bad\n" + b'{"tool":"ignore"}\n')
        yield
        path.write_bytes(b"")
        yield
        path.write_bytes(sample)
        yield
        path.write_bytes(b'{"tool":"watch2","more":"a longer replacement"}\n')
        yield
        other = path.with_suffix(".tmp")
        other.write_bytes(sample * 3)
        os.replace(other, path)
        yield
        path.unlink()
        yield
        path.write_bytes(sample)
        yield

    actions = steps()

    def wait(delay):
        assert delay == 0.5
        if next(actions, "stop") is not None:
            raise KeyboardInterrupt

    monkeypatch.setattr(calllog.time, "sleep", wait)
    calllog.main(["--follow", "-n", "0", "--json", "--tool", "watch"])
    output = capsys.readouterr()
    assert "尚无记录" in output.err
    assert [json.loads(line)["tool"] for line in output.out.splitlines()] == [
        "watch",
        "watch",
        "watch2",
        "watch",
        "watch",
        "watch",
        "watch",
    ]


@pytest.mark.parametrize("count", [0, 1, 10])
def test_existing_unfinished_line(monkeypatch, capsys, count):
    path = calllog.log_path()
    calllog.record("initial", {})
    with path.open("ab") as stream:
        stream.write(b'{"tool":"pending"')
    appended = False

    def wait(_):
        nonlocal appended
        if appended:
            raise KeyboardInterrupt
        with path.open("ab") as stream:
            stream.write(b"}\n")
        appended = True

    monkeypatch.setattr(calllog.time, "sleep", wait)
    calllog.main(["-f", "--json", "-n", str(count)])
    names = [json.loads(line)["tool"] for line in capsys.readouterr().out.splitlines()]
    assert names == (["initial"] if count else []) + ["pending"]


@pytest.mark.parametrize("text_only", [False, True])
def test_stdio_success_failure_and_discovery(tmp_path, text_only):
    (projects.HOME / "servers.toml").write_bytes(
        (ROOT / "examples/servers.example.toml").read_bytes()
    )
    log = tmp_path / "local" / "calls.jsonl"
    code = """
import sys
sys.path.insert(0,sys.argv[1])
import transport,server
def deny(*a, **kw):
    raise AssertionError("Unexpected network activity")
transport.connect=deny
server.mcp.run(transport="stdio")
"""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-IBu", "-X", "utf8", "-c", code, str(ROOT / "src")],
        cwd=str(tmp_path),
        env={
            "CODEX_HOME": str(tmp_path),
            PREFIX + "_PATH": str(log),
            "SSHLAB_MCP_TEXT_ONLY": str(int(text_only)),
        },
    )

    async def run():
        async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
            await session.initialize()
            assert len((await session.list_tools()).tools) == 48
            assert not log.exists()
            for op, args in [
                ("project_list", {"project_id": "demo"}),
                ("server_list", {}),
                ("workspace_status", {"source": "cache"}),
            ]:
                reply = await session.call_tool(op, args)
                assert not reply.isError
                entry = rows(log)[-1]
                if text_only:
                    assert reply.structuredContent is None
                    result = json.loads(reply.content[0].text)
                else:
                    result = reply.structuredContent
                assert entry["result"] == result and entry["ok"]
                assert entry["tool"] == op and entry["duration_ms"] >= 0
                assert entry["project_id"] == "demo" and entry["protocol"]
                assert entry["args"]["project_id"] == args.get("project_id", "")
            denied = await session.call_tool(
                "sync_preview",
                {
                    "server_id": "review",
                    "paths": ["train.py"],
                    "group": "mambair",
                },
            )
            assert denied.isError and "权限" in denied.content[0].text
            failed = await session.call_tool(
                "workspace_status", {"project_id": "missing"}
            )
            assert failed.isError
            assert not (await session.call_tool("project_list", {})).isError

    asyncio.run(run())
    records = rows(log)
    assert len(records) == 6 and len({r["session"] for r in records}) == 1
    assert records[0]["session"] not in ("", "local")
    assert records[2]["args"]["server_id"] == records[2]["server_id"] == "lab"
    assert records[2]["args"]["source"] == "cache"
    assert not records[3]["ok"] and records[3]["server_id"] == "review"
    assert "权限" in records[3]["error"]
    assert not records[4]["ok"] and records[4]["project_id"] == "missing"
    assert "ProjectError" in records[4]["error"]
    assert records[5]["ok"]
    assert not calllog.log_path().exists()


def test_size_cap_is_hard_and_periodic_cleanup_is_throttled(monkeypatch):
    monkeypatch.setenv(PREFIX + "_MAX_BYTES", "2048")
    monkeypatch.setenv(PREFIX + "_CLEANUP_HOURS", "24")
    path = calllog.log_path()
    for i in range(40):
        calllog.record("t", {"i": i}, {"text": "x" * 300, "id": i})
        assert path.stat().st_size <= 2048
    records = rows(path)
    assert records and records[-1]["result"]["id"] == 39
    assert all(isinstance(r, dict) for r in records)
    # An expired record is not scanned away before the cleanup period.
    old = {"tool": "old", "ts": clock.time() - 40 * 86400, "duration_ms": 1}
    with path.open("ab") as stream:
        stream.write((json.dumps(old) + "\n").encode())
    calllog.record("recent", {})
    assert any(r["tool"] == "old" for r in rows(path))
    now = clock.time()
    marker = calllog._marker(path)
    os.utime(marker, (now - 25 * 3600, now - 25 * 3600))
    calllog.record("after-due", {})
    names = [r["tool"] for r in rows(path)]
    assert "old" not in names and names[-1] == "after-due"


def test_retention_disabled_and_maintain(monkeypatch):
    path = calllog.log_path()
    old = {"tool": "old", "ts": clock.time() - 40 * 86400, "time": "x"}
    with path.open("ab") as stream:
        stream.write((json.dumps(old) + "\n").encode())
    monkeypatch.setenv(PREFIX + "_RETENTION_DAYS", "0")
    calllog.maintain()
    assert [r["tool"] for r in rows(path)] == ["old"]
    calllog._marker(path).unlink()
    monkeypatch.delenv(PREFIX + "_RETENTION_DAYS")
    calllog.maintain()
    assert not path.exists() or rows(path) == []
    assert calllog._marker(path).exists()


def test_limits_and_oversized_record(monkeypatch):
    monkeypatch.setenv(PREFIX + "_MAX_BYTES", str(1000 * 1024 * 1024))
    assert calllog._max_bytes() == 30 * 1024 * 1024
    for bad in ("-1", "bad", "0"):
        monkeypatch.setenv(PREFIX + "_MAX_BYTES", bad)
        assert calllog._max_bytes() == 30 * 1024 * 1024
    monkeypatch.setenv(PREFIX + "_RETENTION_DAYS", "-1")
    assert calllog._retention_days() == 30
    monkeypatch.setenv(PREFIX + "_CLEANUP_HOURS", "0")
    assert calllog._cleanup_hours() == 24
    monkeypatch.setenv(PREFIX + "_MAX_BYTES", "600")
    calllog.record("huge", {"text": "a" * 5000}, {"text": "b" * 5000})
    path = calllog.log_path()
    assert path.stat().st_size <= 600
    (row,) = rows(path)
    assert row["tool"] == "huge" and row["args_truncated"] and row["result_truncated"]
    size = path.stat().st_size
    monkeypatch.setenv(PREFIX + "_MAX_BYTES", "100")
    calllog.record("too-big", {"x": 1})
    assert path.stat().st_size == size


def test_time_and_error_filters(monkeypatch, capsys):
    path = calllog.log_path()
    now = clock.time()

    def stamp(ts):
        return (
            datetime.fromtimestamp(ts).astimezone().isoformat(timespec="milliseconds")
        )

    data = [
        {
            "tool": "ok",
            "ts": now - 60,
            "time": stamp(now - 60),
            "ok": True,
            "duration_ms": 1,
        },
        {
            "tool": "bad",
            "ts": now - 30,
            "ok": False,
            "duration_ms": 2,
            "error": "RuntimeError: boom",
        },
        {"tool": "legacy", "ts": now, "ok": True, "duration_ms": 3},
    ]
    with path.open("ab") as stream:
        for row in data:
            stream.write((json.dumps(row) + "\n").encode())
    calllog.main(["--errors", "--from-start", "--json"])
    out = capsys.readouterr().out.splitlines()
    assert [json.loads(line)["tool"] for line in out] == ["bad"]
    since = datetime.fromtimestamp(now - 45).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    until = datetime.fromtimestamp(now + 1).astimezone().strftime("%Y-%m-%d")
    calllog.main(["--since", since, "--until", until, "--from-start", "--json"])
    out = capsys.readouterr().out.splitlines()
    assert [json.loads(line)["tool"] for line in out] == ["bad", "legacy"]
    with pytest.raises(SystemExit) as failure:
        calllog.main(["--since", "not-a-time"])
    assert failure.value.code == 2
    with pytest.raises(SystemExit) as failure:
        calllog.main(["--since", "2099-01-01", "--until", "2000-01-01"])
    assert failure.value.code == 2


def test_display_has_full_date(monkeypatch, capsys):
    calllog.record("dated", {})
    calllog.main(["-n", "1"])
    text = capsys.readouterr().out
    assert re.search(r"\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\]", text)


def test_threads_with_cap(monkeypatch):
    monkeypatch.setenv(PREFIX + "_MAX_BYTES", "4096")
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(
            pool.map(
                lambda i: calllog.record("t", {"i": i}, {"v": "x" * 80}), range(120)
            )
        )
    path = calllog.log_path()
    assert path.stat().st_size <= 4096
    assert all(isinstance(r, dict) for r in rows(path))


@pytest.mark.parametrize("count", [0, 2])
def test_follow_resumes_after_size_cleanup(monkeypatch, capsys, count):
    monkeypatch.setenv(PREFIX + "_MAX_BYTES", "4096")
    for number in range(14):
        calllog.record("task", {"n": number, "value": "x" * 90})
    prior = rows()
    original = calllog.log_path().stat().st_ino
    fresh = []

    def wait(_):
        if fresh:
            raise KeyboardInterrupt
        for number in range(14, 30):
            calllog.record("task", {"n": number, "value": "x" * 90})
            fresh.append(number)
            if calllog.log_path().stat().st_ino != original:
                return
        pytest.fail("expected a size trim")

    monkeypatch.setattr(calllog.time, "sleep", wait)
    calllog.main(["--follow", "--json", "-n", str(count)])
    seen = [
        json.loads(line)["args"]["n"] for line in capsys.readouterr().out.splitlines()
    ]
    assert seen == ([r["args"]["n"] for r in prior[-count:]] if count else []) + fresh


def test_expiry_preserves_appends_during_scan(monkeypatch):
    path = calllog.log_path()
    path.write_bytes(b'{"tool":"expired","ts":1}\n')
    timestamp = calllog._timestamp

    def append(row):
        calllog._append(path, b'{"tool":"fresh"}\n')
        return timestamp(row)

    monkeypatch.setattr(calllog, "_timestamp", append)
    calllog.maintain()
    assert rows() == [{"tool": "fresh"}]


@pytest.mark.parametrize("cap", [1200, 8192])
def test_partial_log_cannot_swallow_next_record(monkeypatch, cap):
    monkeypatch.setenv(PREFIX + "_MAX_BYTES", str(cap))
    path = calllog.log_path()
    calllog.record("first", {})
    with path.open("ab") as f:
        f.write(b'{"tool":"' + b"x" * 1000)
    calllog.record("latest", {})
    assert [row["tool"] for row in rows()] == ["first", "latest"]
    assert path.stat().st_size <= cap


def test_background_cleanup_allows_concurrent_trim(monkeypatch):
    path = calllog.log_path()
    path.write_bytes(
        (b'{"tool":"expired","ts":1,"result":"' + b"x" * 4096 + b'"}\n') * 256
    )
    pause, resume = threading.Event(), threading.Event()
    original = calllog._timestamp

    def slow(row):
        if not pause.is_set():
            pause.set()
            resume.wait(timeout=10)
        return original(row)

    monkeypatch.setattr(calllog, "_timestamp", slow)
    prior = calllog.stats()
    calllog.maintain()
    try:
        assert pause.wait(timeout=5)
        with calllog.open_reader(path) as reader:
            monkeypatch.setenv(PREFIX + "_MAX_BYTES", "4096")
            calllog.record("during", {})
            assert reader.readline().startswith(b'{"tool":"expired"')
            assert rows()[-1]["tool"] == "during"
    finally:
        resume.set()
        assert calllog._maintenance.acquire(timeout=10)
        calllog._maintenance.release()
    assert [row["tool"] for row in rows()] == ["during"]
    assert calllog.stats()["skipped"] == prior["skipped"]
    assert not list(path.parent.glob(".calls-*"))
