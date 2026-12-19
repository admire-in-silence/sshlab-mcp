"""Local configuration operations shared by MCP tools and the DSH page."""

import json
import re
import sys
from pathlib import Path

import profiles
import projects


def pointer_path():
    return Path.home() / ".sshlab-mcp" / "dsh.json"


def _paths():
    return {
        "config_home": str(projects.HOME),
        "servers": str(profiles.CONFIG),
        "projects": str(projects.REGISTRY),
        "dsh_pointer": str(pointer_path()),
    }


def _entry():
    return Path(__file__).with_name("launch.py").as_posix()


def client_config():
    python = Path(sys.executable).resolve().as_posix()
    entry = _entry()
    args = ["-I", "-B", "-X", "utf8", entry]
    codex = "\n".join(
        [
            "[mcp_servers.sshlab_mcp]",
            f"command = {json.dumps(python, ensure_ascii=False)}",
            "args = " + json.dumps(args, ensure_ascii=False),
        ]
    )
    return {
        "server_name": "sshlab_mcp",
        "command": python,
        "args": args,
        "mcpServers": {"sshlab_mcp": {"command": python, "args": args}},
        "codex_toml": codex,
        "dsh_pointer": str(pointer_path()),
        "dsh_pointer_exists": pointer_path().is_file(),
        "paths": _paths(),
    }


def ssh_config_path():
    return Path.home() / ".ssh" / "config"


def ssh_hosts(path=None):
    """Read simple Host blocks from ~/.ssh/config for the import dropdown."""
    path = Path(path) if path is not None else ssh_config_path()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    defaults = {}
    entries = {}
    current = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parsed = re.match(r"^\s*([^\s=]+)\s*(?:=\s*)?(.*)$", line)
        if parsed is None:
            continue
        key = parsed.group(1).strip().lower()
        value = parsed.group(2).split("#", 1)[0].strip()
        if key == "host":
            current = [part for part in value.split() if part]
            continue
        if key == "match":
            current = None
            continue
        if key not in ("hostname", "user", "port"):
            continue
        if current is None:
            defaults.setdefault(key, value)
            continue
        for pattern in current:
            if pattern == "*":
                defaults.setdefault(key, value)
            elif any(char in pattern for char in "*?!"):
                continue
            else:
                entries.setdefault(pattern, {}).setdefault(key, value)
    result = []
    for alias in sorted(entries):
        values = entries[alias]
        port_text = values.get("port") or defaults.get("port", "22")
        try:
            port = int(port_text)
        except (TypeError, ValueError):
            port = 22
        result.append(
            {
                "alias": alias,
                "host": values.get("hostname") or alias,
                "port": port,
                "username": values.get("user") or defaults.get("user", ""),
            }
        )
    return result


def _servers():
    if not profiles.CONFIG.exists():
        return "", {}, None
    with projects.bind(None):
        try:
            active, entries = profiles.load()
        except profiles.ProfileError as exc:
            return "", {}, str(exc)
    return active, entries, None


def _projects():
    try:
        return projects.catalog(), None
    except projects.ProjectError as exc:
        return {}, str(exc)


def overview():
    active, entries, server_error = _servers()
    rows = []
    for alias, profile in entries.items():
        rows.append(
            {
                "server_id": alias,
                "name": profile.name or alias,
                "host": profile.host,
                "port": profile.port,
                "username": profile.username,
                "permissions": list(profile.permissions),
                "active": alias == active,
                "credential_configured": profiles.has_password(profile),
            }
        )
    items, project_error = _projects()
    project_rows = []
    for p in items.values():
        project_rows.append(
            {
                "project_id": p.id,
                "name": p.name,
                "local_root": p.local.as_posix(),
                "remote_root": p.root,
                "python": p.python,
                "servers": list(p.servers),
                "permissions": list(p.permissions),
                "primary": p.primary,
                "datasets": p.datasets,
                "groups": [
                    {"name": key, "local": pair[0], "remote": pair[1]}
                    for key, pair in p.groups.items()
                ],
            }
        )
    return {
        "ok": True,
        "service": {"entry": _entry(), "python": Path(sys.executable).as_posix()},
        "paths": _paths(),
        "dsh_pointer": {
            "path": str(pointer_path()),
            "exists": pointer_path().is_file(),
        },
        "capabilities": list(projects.CAPABILITIES),
        "servers": rows,
        "projects": project_rows,
        "ssh_hosts": ssh_hosts(),
        "warnings": [x for x in (server_error, project_error) if x],
    }


def public_status():
    data = overview()
    data["servers"] = [
        {
            "server_id": row["server_id"],
            "name": row["name"],
            "active": row["active"],
            "permissions": row["permissions"],
            "credential_configured": row["credential_configured"],
        }
        for row in data["servers"]
    ]
    data["projects"] = [
        {
            "project_id": row["project_id"],
            "name": row["name"],
            "servers": row["servers"],
            "permissions": row["permissions"],
        }
        for row in data["projects"]
    ]
    data["client"] = {
        "command": Path(sys.executable).resolve().as_posix(),
        "args": ["-I", "-B", "-X", "utf8", _entry()],
        "password_setup": "bash sshlab-mcp.sh passwd <server_id>",
    }
    return data


def _permissions(value, default):
    if value is None:
        return tuple(default)
    if not isinstance(value, (list, tuple)):
        raise profiles.ProfileError("权限应为数组。")
    for item in value:
        if not isinstance(item, str) or item not in projects.CAPABILITIES:
            raise profiles.ProfileError("权限值无效。")
    return tuple(dict.fromkeys(value))


def update_server(
    alias,
    host=None,
    port=None,
    username=None,
    name=None,
    permissions=None,
    password=None,
):
    alias = profiles.check_alias(alias)
    if password is not None and password != "" and not isinstance(password, str):
        raise profiles.ProfileError("密码格式无效。")
    with projects.bind(None):
        if not profiles.CONFIG.exists():
            raise profiles.ProfileError("缺少 servers.toml，无法修改服务器。")
        _, entries = profiles.load()
        old = entries.get(alias)
        if old is None:
            raise profiles.ProfileError("服务器别名不存在，未覆盖。")
        new_host = old.host if host is None else host
        new_username = old.username if username is None else username
        new_name = old.name if name is None else (name or alias)
        if port is None:
            new_port = old.port
        else:
            try:
                new_port = int(port)
            except (TypeError, ValueError):
                raise profiles.ProfileError("端口应为 1 至 65535 的整数。") from None
        grants = (
            old.permissions
            if permissions is None
            else _permissions(permissions, projects.CAPABILITIES)
        )
        profile = profiles.Profile(
            alias, new_host, new_port, new_username, new_name, grants
        )
        identity_changed = (
            old.host.lower(),
            old.port,
            old.username,
        ) != (profile.host.lower(), profile.port, profile.username)
        existed = profiles.has_password(profile)
        saved_password = False
        if password:
            profiles.save_password(profile, password, replace=True)
            saved_password = True
        try:
            profiles.update(profile)
        except Exception:
            if saved_password and not existed:
                profiles.delete_password(profile)
            raise
        if identity_changed and saved_password:
            profiles.delete_password(old)
        credential = profiles.has_password(profile)
    return {
        "server_id": alias,
        "credential_configured": credential,
        "identity_changed": identity_changed,
        "hint": None
        if credential is not False
        else f"连接身份已修改，请在本机终端或页面重新设置 SSH 密码：bash sshlab-mcp.sh passwd {alias}",
    }


def add_server(
    alias, host, username, port=22, name="", permissions=None, password=None
):
    alias = profiles.check_alias(alias)
    try:
        port = int(port)
    except (TypeError, ValueError):
        raise profiles.ProfileError("端口应为 1 至 65535 的整数。") from None
    grants = _permissions(permissions, projects.CAPABILITIES)
    with projects.bind(None):
        if profiles.CONFIG.exists():
            _, existing = profiles.load()
            if alias in existing:
                raise profiles.ProfileError("该别名已存在，未覆盖。")
        profile = profiles.Profile(alias, host, port, username, name or alias, grants)
        if password is not None and password != "":
            if not isinstance(password, str):
                raise profiles.ProfileError("密码格式无效。")
            profiles.register_with_password(profile, password)
            credential = True
        else:
            profiles.register(profile)
            credential = False
    return {
        "server_id": alias,
        "credential_configured": credential,
        "hint": None
        if credential
        else f"请在本机终端运行 bash sshlab-mcp.sh passwd {alias} 录入 SSH 密码。",
    }


def set_password(alias, password):
    alias = profiles.check_alias(alias)
    if not isinstance(password, str) or not password:
        raise profiles.ProfileError("密码不能为空。")
    with projects.bind(None):
        profile = profiles.select(alias)
        profiles.save_password(profile, password, replace=True)
    return {"server_id": alias, "credential_configured": True}


def _project_for_server(alias):
    alias = profiles.check_alias(alias)
    for project in projects.catalog().values():
        if not project.servers or alias in project.servers:
            try:
                project.check()
            except projects.ProjectError:
                continue
            return project
    raise projects.ProjectError("没有可用项目包含该服务器；请先登记项目。")


def test_server(alias, *, switch=False):
    import connections

    project = _project_for_server(alias)
    with projects.bind(project):
        data = connections.check(alias, switch=switch)
    return {
        "server_id": data["server_id"],
        "connected": True,
        "switched": data.get("switched", False),
        "root": data.get("root", ""),
        "python": data.get("python", ""),
        "gpu_count": len(data.get("gpu", [])),
    }


def project_directory(location, *, require_absolute=False):
    """Resolve CLI and MCP input before launch.py's change of directory."""
    if not isinstance(location, str):
        raise projects.ProjectError("请指定本机项目目录。")
    if (
        sys.platform == "win32"
        and location.startswith("/")
        and len(location) >= 3
        and location[2] == "/"
        and location[1].isalpha()
    ):
        location = location[1] + ":" + location[2:]
    local = Path(location).expanduser()
    if not local.is_absolute():
        if require_absolute or local.anchor:
            raise projects.ProjectError("请指定本机项目绝对路径。")
        local = projects.START / local
    local = projects.local_root(local.as_posix())
    if not local.is_dir():
        raise projects.ProjectError("本机目录不存在。")
    return local


def add_project(
    new_project_id,
    local_root,
    remote_root,
    python,
    servers,
    name="",
    primary="src",
    local_code=".",
    remote_code="src",
    datasets="",
    permissions=None,
):
    key = projects.identifier(new_project_id)
    if not isinstance(servers, (list, tuple)) or not servers:
        raise projects.ProjectError("请至少指定一个服务器别名。")
    servers = [profiles.check_alias(x) for x in servers]
    local = project_directory(local_root)
    group = projects.identifier(primary)
    grants = list(
        dict.fromkeys(
            [
                "READ",
                "INDEX",
                *(_permissions(permissions, []) if permissions is not None else []),
            ]
        )
    )
    data = {
        "local_root": local.as_posix(),
        "remote_root": remote_root,
        "python": python,
        "primary": group,
        "name": name or local.name,
        "servers": servers,
        "permissions": grants,
    }
    if datasets:
        data["datasets"] = datasets

    def quote(value):
        return json.dumps(value, ensure_ascii=False)

    lines = [
        "",
        f"[projects.{key}]",
        *(f"{k} = {quote(v)}" for k, v in data.items()),
        f"[projects.{key}.groups]",
        f"{group} = {quote([local_code, remote_code])}",
        "",
    ]
    with profiles.editing():
        current = projects.catalog()
        if key in current:
            raise projects.ProjectError("项目标识已存在，未覆盖。")
        old = projects.REGISTRY.read_bytes() if projects.REGISTRY.exists() else None
        with projects.bind(None):
            aliases = profiles.load()[1]
        if not set(servers) <= aliases.keys():
            raise projects.ProjectError("服务器别名尚未登记。")
        proposed = (old or b"") + ("\n" + "\n".join(lines)).encode("utf8")
        parsed = projects.decode(proposed)
        if set(parsed) != {*current, key} or any(
            current[k] != parsed[k] for k in current
        ):
            raise projects.ProjectError("项目配置已变化，请重新核对。")
        parsed[key].check()
        profiles.atomic_save(projects.REGISTRY, proposed, old)
    p = parsed[key]
    return {
        "project_id": key,
        "name": p.name,
        "local_root": p.local.as_posix(),
        "remote_root": p.root,
        "python": p.python,
        "servers": list(p.servers),
        "permissions": list(p.permissions),
        "groups": [
            {"name": g, "local": pair[0], "remote": pair[1]}
            for g, pair in p.groups.items()
        ],
    }
