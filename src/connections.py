"""Bound client sessions. The default alias is resolved once per operation."""

import atexit
from contextlib import contextmanager
from threading import RLock, local

import profiles
from transport import Workspace

_lock = RLock()
_clients = {}
_lane = local()


@contextmanager
def priority(enabled, profile=None):
    old = getattr(_lane, "priority", False)
    old_profile = getattr(_lane, "profile", None)
    _lane.profile = profile
    _lane.priority = enabled
    try:
        yield
    finally:
        _lane.priority = old
        _lane.profile = old_profile


def bound(server_id):
    expected = getattr(_lane, "profile", None)
    profile = profiles.select(server_id, expected.scope if expected else None)
    if expected and expected.permissions != profile.permissions:
        raise profiles.ProfileError("服务器权限已变更，请重新发起请求。")
    return profile


def session(server_id=""):
    profile = bound(server_id)
    with _lock:
        key = (profile.scope, getattr(_lane, "priority", False))
        if key in _clients and _clients[key].profile != profile:
            _clients.pop(key).close()
        if key not in _clients:
            _clients[key] = Workspace(profile)
        return _clients[key]


@atexit.register
def close():
    with _lock:
        for client in _clients.values():
            client.close()
        _clients.clear()


def check(server_id="", *, switch=False):
    profile = bound(server_id)
    client = Workspace(profile)
    try:
        result = client.call("health")
    finally:
        client.close()
    if result.get("root") != profile.root or result.get("python") != profile.python:
        raise profiles.ProfileError("工作目录或训练解释器与项目要求不符。")
    if switch:
        profiles.activate(profile)
    return {"server_id": profile.alias, "switched": switch, **result}
