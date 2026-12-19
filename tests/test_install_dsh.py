import subprocess

import pytest

import install_dsh


def test_select_registry_picks_fastest_reachable_source():
    speeds = {
        "registry.npmjs.org": 100.0,
        "registry.npmmirror.com": 300.0,
    }

    def prober(url):
        host = url.split("/")[2]
        rate = speeds.get(host)
        return {"bytes_per_second": rate} if rate is not None else None

    selected = install_dsh.select_registry(env={}, prober=prober)
    assert selected["registry"] == "https://registry.npmmirror.com/"
    assert selected["source"] == "mirror"
    assert selected["candidates"] == [
        "https://registry.npmmirror.com/",
        "https://registry.npmjs.org/",
    ]
    speeds["registry.npmjs.org"] = 500.0
    selected = install_dsh.select_registry(env={}, prober=prober)
    assert selected["registry"] == "https://registry.npmjs.org/"
    assert selected["source"] == "official"


def test_select_registry_handles_overrides_and_unreachable_sources():
    def unreachable(url):
        raise OSError("offline")

    explicit = install_dsh.select_registry(
        env={"SSHLAB_MCP_NPM_REGISTRY": "https://mirror.example/"},
        prober=unreachable,
    )
    assert explicit == {
        "registry": "https://mirror.example/",
        "source": "explicit",
        "candidates": ["https://mirror.example/"],
        "probes": [],
    }
    configured = install_dsh.select_registry(
        env={"npm_config_registry": "https://corp.example/"},
        prober=unreachable,
    )
    assert configured["registry"] is None
    assert configured["source"] == "env"
    fallback = install_dsh.select_registry(env={}, prober=unreachable)
    assert fallback["registry"] is None
    assert fallback["source"] == "default"
    assert fallback["candidates"] == []


def test_probe_registry_measures_stream_and_reports_failures():
    class Response:
        status = 200

        def __init__(self, data):
            self.data = data

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit):
            return self.data[:limit]

    times = iter([10.0, 12.0])
    probe = install_dsh.probe_registry(
        "https://registry.npmjs.org/sshlab-mcp-dsh",
        opener=lambda url, timeout: Response(b"x" * 100),
        clock=lambda: next(times),
    )
    assert probe["bytes"] == 100
    assert probe["bytes_per_second"] == 50.0

    def broken(url, timeout):
        raise OSError("offline")

    assert install_dsh.probe_registry("https://example.invalid/", opener=broken) is None


def test_install_retries_other_reachable_registry_on_failure():
    calls = []

    def runner(command, check, env):
        calls.append((command, check, env.get("npm_config_registry")))
        return subprocess.CompletedProcess(command, 1 if len(calls) == 1 else 0)

    def prober(url):
        host = url.split("/")[2]
        return {"bytes_per_second": 200.0 if host == "registry.npmjs.org" else 100.0}

    result = install_dsh.install(
        "web",
        dsh="C:/tools/dsh.cmd",
        env={},
        prober=prober,
        runner=runner,
    )
    assert result["registry"] == "https://registry.npmmirror.com/"
    assert result["attempts"] == [
        "https://registry.npmjs.org/",
        "https://registry.npmmirror.com/",
    ]
    assert calls == [
        (
            ["C:/tools/dsh.cmd", "plugin", "--profile", "web", "add", "sshlab-mcp-dsh"],
            False,
            "https://registry.npmjs.org/",
        ),
        (
            ["C:/tools/dsh.cmd", "plugin", "--profile", "web", "add", "sshlab-mcp-dsh"],
            False,
            "https://registry.npmmirror.com/",
        ),
    ]


def test_install_honors_configured_registry_and_rejects_invalid_profile(monkeypatch):
    calls = []

    def runner(command, check, env):
        calls.append(env.get("npm_config_registry"))
        return subprocess.CompletedProcess(command, 0)

    result = install_dsh.install(
        "web",
        dsh="dsh",
        env={"npm_config_registry": "https://corp.example/"},
        prober=lambda url: (_ for _ in ()).throw(AssertionError("must not probe")),
        runner=runner,
    )
    assert result["registry"] is None
    assert result["source"] == "env"
    assert calls == ["https://corp.example/"]
    with pytest.raises(ValueError):
        install_dsh.install("", dsh="dsh", env={}, runner=runner)
    monkeypatch.setattr(install_dsh.shutil, "which", lambda name: None)
    with pytest.raises(ValueError):
        install_dsh.install("web", dsh=None, env={}, runner=runner)
