"""Local, cross-process scheduling and per-server isolation checks."""

import subprocess
import sys
from pathlib import Path

import pytest

import connections
import profiles
import transport


def test_reserved_slots_across_processes(tmp_path, monkeypatch):
    a = profiles.Profile("lab", "example.invalid", 22, "test")
    b = profiles.Profile("other", "other.invalid", 22, "test")
    script = """
from pathlib import Path
import sys,ledger,profiles,transport
import projects
projects.PROJECT.set(projects.catalog()["demo"])
p=profiles.Profile('lab','example.invalid',22,'test')
try:
    with transport.request_slot(p,'scan',0):raise AssertionError('ordinary queue exceeded')
except TimeoutError:pass
with transport.request_slot(p,'status',0):print('reserved')
"""
    with transport.request_slot(a, "scan", 0), transport.request_slot(a, "bulk", 0):
        with pytest.raises(TimeoutError), transport.request_slot(a, "list", 0):
            pass
        result = subprocess.run(
            [sys.executable, "-B", "-c", script, str(tmp_path)],
            cwd=Path(__file__).resolve().parents[1] / "src",
            check=True,
            capture_output=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert result.stdout.strip() == b"reserved"
        with (
            transport.request_slot(b, "scan", 0),
            transport.request_slot(a, "status", 0),
            transport.request_slot(a, "lookup", 0),
            pytest.raises(TimeoutError),
            transport.request_slot(a, "status", 0),
        ):
            pass
    with transport.request_slot(a, "scan", 0):
        pass


def test_separate_sessions_and_recheck(tmp_path, monkeypatch):
    from dataclasses import replace

    p = profiles.Profile("lab", "example.invalid", 22, "test")
    selected = [p]
    monkeypatch.setattr(profiles, "select", lambda *args: selected[0])
    monkeypatch.setattr(connections, "_clients", {})
    regular = connections.session("lab")
    with connections.priority(True, p):
        priority = connections.session("lab")
        assert priority is not regular
        assert connections.session("lab") is priority
        selected[0] = replace(p, permissions=("READ",))
        with pytest.raises(profiles.ProfileError):
            connections.session("lab")
    monkeypatch.setattr(
        regular, "start", lambda: pytest.fail("unexpected network request")
    )
    with pytest.raises(profiles.ProfileError):
        regular.call("put")
    connections.close()
