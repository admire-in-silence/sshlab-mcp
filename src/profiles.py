"""User-local connection profiles. No secrets in config, logs, CLI options or repr."""

import hashlib
import json
import os
import re
import tomllib
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cached_property, lru_cache
from pathlib import Path

import projects
import timings

HOME = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex") / "sshlab-mcp"
CONFIG = HOME / "servers.toml"
CAPABILITIES = projects.CAPABILITIES


class ProfileError(RuntimeError):
    pass


def check_alias(alias):
    if not isinstance(alias, str) or not re.fullmatch("[a-z][a-z0-9_-]{0,31}", alias):
        raise ProfileError(
            "服务器别名只允许小写字母开头的 1 至 32 位小写字母、数字、横线或下划线。"
        )
    return alias


@dataclass(frozen=True)
class Profile:
    alias: str
    host: str = field(repr=False)
    port: int = field(repr=False)
    username: str = field(repr=False)
    name: str = ""
    permissions: tuple[str, ...] = CAPABILITIES
    project: projects.Project | None = field(
        default_factory=projects.PROJECT.get, repr=False
    )

    def __post_init__(self):
        check_alias(self.alias)
        if not isinstance(self.permissions, (tuple, list)) or not all(
            isinstance(p, str) and p in CAPABILITIES for p in self.permissions
        ):
            raise ProfileError("无效的服务器权限。")
        object.__setattr__(self, "permissions", tuple(self.permissions))
        if self.project:
            grants = self.project.target(self.alias)[2]
            object.__setattr__(
                self, "permissions", tuple(p for p in self.permissions if p in grants)
            )
        if not all(
            isinstance(s, str) and s.isprintable() and s.strip() == s
            for s in (self.host, self.username, self.name)
        ):
            raise ProfileError("连接字段含无效字符，请检查 servers.toml。")
        if not self.host or not self.username or any(c.isspace() for c in self.host):
            raise ProfileError("主机名和用户名不能为空，主机名中不能有空格。")
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ProfileError("端口应为 1 至 65535 的整数。")

    def identity(self, *tail):
        values = [self.alias, self.host.lower(), self.port, self.username, *tail]
        key = hashlib.sha256(json.dumps(values).encode("ascii")).hexdigest()[:24]
        return f"{self.alias}-{key}"

    @property
    def root(self):
        return projects.require(self.project).target(self.alias)[0]

    @property
    def python(self):
        return projects.require(self.project).target(self.alias)[1]

    @cached_property
    def scope(self):
        # A pure identity calculation. Path validation belongs to project
        # selection and ledger.directory(), including on every new request.
        p = self.project
        if p is None:
            raise projects.ProjectError("请先选择项目。")
        root, python, _ = p.target(self.alias)
        if p.legacy:
            return self.identity(root, python)
        return self.identity(root, python, p.id, str(p.local).casefold())

    @property
    def target(self):
        return "SSHLabMCP/" + self.identity(*projects.credential_salt())

    def require(self, *names):
        if any(x not in self.permissions for x in names):
            raise ProfileError("此服务器未启用该操作的权限。请检查本机服务器配置。")

    @property
    def jobs(self):
        return projects.require(self.project).runs + "/sshlab_mcp/" + self.scope


@lru_cache(maxsize=4)
def _parse_servers(raw):
    # Cache only validated connection fields, never project-specific grants.
    cfg = tomllib.loads(raw.decode("utf-8-sig"))
    if set(cfg) != {"active_server", "servers"} or not isinstance(cfg["servers"], dict):
        raise ProfileError("servers.toml 需要 active_server 和 servers 配置。")
    for data in cfg["servers"].values():
        if not isinstance(data, dict) or set(data) - {
            "name",
            "host",
            "port",
            "username",
            "permissions",
        }:
            raise ProfileError(
                "仅允许 name、host、port、username 和 permissions。密码请用 passwd 存入 Windows。"
            )
    return cfg


@timings.stage("config_ms")
def load():
    try:
        project = projects.PROJECT.get()
        projects.verify(project)
        cfg = _parse_servers(CONFIG.read_bytes())
        profiles = {}
        for key, data in cfg["servers"].items():
            profiles[key] = Profile(key, **data)
        active = check_alias(cfg["active_server"])
        if active not in profiles:
            raise ProfileError("默认服务器不存在，请检查 active_server。")
        if project and project.servers:
            profiles = {k: v for k, v in profiles.items() if k in project.servers}
            if not profiles:
                raise ProfileError("项目没有可用服务器，请检查本机登记的服务器别名。")
            if active not in profiles:
                active = next(iter(profiles)) if len(profiles) == 1 else ""
        return active, profiles
    except FileNotFoundError:
        raise ProfileError(
            "缺少 servers.toml，请先用 sshlab-mcp.sh add 添加服务器。"
        ) from None
    except (OSError, ValueError, TypeError, KeyError):
        raise ProfileError(
            "无法读取服务器配置，请检查 servers.toml 的格式和权限。"
        ) from None


def select(alias="", expected_scope=None):
    active, entries = load()
    profile = entries.get(active if alias == "" else check_alias(alias))
    if profile is None:
        raise ProfileError("请显式指定项目允许的服务器。用 server_list 查看别名。")
    if expected_scope is not None and profile.scope != expected_scope:
        raise ProfileError("服务器配置已改变，已阻止操作旧任务。")
    return profile


def atomic_save(path, data, original):
    """Compare just before replacing. No backup containing legacy plaintext."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(".ssh-profile-" + uuid.uuid4().hex + ".tmp")
    handle = temp.open("xb")
    try:
        with handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if (
            path.is_symlink()
            or (path.read_bytes() if path.exists() else None) != original
        ):
            raise ProfileError("文件被并发修改，未覆盖。请重新检查。")
        if os.name == "nt" and original is not None:
            # PyWin32 takes the replacement first. Preserve the destination's ACL.
            import pywintypes
            import win32file

            try:
                win32file.ReplaceFile(str(temp), str(path), None, 0)
            except pywintypes.error:
                raise ProfileError("无法更新文件，请检查占用和权限。") from None
        else:
            os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def editing():
    import msvcrt

    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    with CONFIG.with_suffix(".lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ProfileError("其他进程正在更新服务器配置，请稍后重试。") from None
        yield


def register(profile):
    with editing():
        data = CONFIG.read_bytes() if CONFIG.exists() else None
        if data is not None:
            with projects.bind(None):
                aliases = load()[1]
            if profile.alias in aliases:
                raise ProfileError("别名已存在。如需更换密码，请使用 passwd。")
            cfg = data.decode("utf-8-sig")
        else:
            cfg = f'active_server = "{profile.alias}"\n'

        def quote(s):
            return json.dumps(s, ensure_ascii=False)

        cfg += (
            f"\n[servers.{profile.alias}]\n"
            f"name = {quote(profile.name)}\n"
            f"host = {quote(profile.host)}\n"
            f"port = {profile.port}\n"
            f"username = {quote(profile.username)}\n"
        )
        if profile.permissions != CAPABILITIES:
            cfg += "permissions = " + quote(list(profile.permissions)) + "\n"
        tomllib.loads(cfg)
        atomic_save(CONFIG, cfg.encode("utf8"), data)


def _server_block(profile, newline="\n"):
    def quote(s):
        return json.dumps(s, ensure_ascii=False)

    lines = [
        f"[servers.{profile.alias}]",
        f"name = {quote(profile.name)}",
        f"host = {quote(profile.host)}",
        f"port = {profile.port}",
        f"username = {quote(profile.username)}",
    ]
    if profile.permissions != CAPABILITIES:
        lines.append("permissions = " + quote(list(profile.permissions)))
    return newline.join(lines) + newline


def update(profile):
    """Replace one server block in place, preserving unrelated lines and comments."""
    with editing():
        data = CONFIG.read_bytes()
        text = data.decode("utf-8-sig")
        pattern = re.compile(
            r"(?m)^[ \t]*\[servers\."
            + re.escape(profile.alias)
            + r"\][ \t]*(?:#.*)?\r?$"
        )
        match = pattern.search(text)
        if match is None:
            raise ProfileError("服务器别名不存在，无法修改。")
        following = re.search(r"(?m)^[ \t]*\[", text[match.end() :])
        end = match.end() + following.start() if following else len(text)
        segment = text[match.start() : end]
        lines = segment.splitlines(keepends=True)
        keep = len(lines)
        while keep > 1 and (
            not lines[keep - 1].strip() or lines[keep - 1].lstrip().startswith("#")
        ):
            keep -= 1
        preserve = "".join(lines[keep:])
        newline = "\r\n" if "\r\n" in text else "\n"
        updated = (
            text[: match.start()]
            + _server_block(profile, newline)
            + preserve
            + text[end:]
        )
        raw = updated.encode("utf8")
        _parse_servers(raw)
        atomic_save(CONFIG, raw, data)


def activate(profile):
    with editing():
        data = CONFIG.read_bytes()
        select(profile.alias, profile.scope)
        old = data.decode("utf-8-sig")
        new, changed = re.subn(
            r"""(?m)^([ \t]*active_server[ \t]*=[ \t]*)["'][a-z0-9_-]+["']""",
            lambda m: m[1] + json.dumps(profile.alias),
            old,
            count=1,
        )
        expected = tomllib.loads(old)
        expected["active_server"] = profile.alias
        if not changed or tomllib.loads(new) != expected:
            raise ProfileError("无法安全更改 active_server，请检查配置文件。")
        atomic_save(CONFIG, new.encode("utf8"), data)


def credential_api():
    try:
        import pywintypes
        import win32cred

        return win32cred, pywintypes.error
    except ImportError:
        raise ProfileError(
            "当前环境无法使用 Windows 凭据管理器，请检查 pywin32。"
        ) from None


def password(profile):
    api, credential_error = credential_api()
    try:
        item = api.CredRead(profile.target, api.CRED_TYPE_GENERIC, 0)
        value = item["CredentialBlob"].decode("utf-16-le")
        if not value or "\0" in value:
            raise ValueError
        return value
    except (credential_error, KeyError, ValueError, AttributeError):
        raise ProfileError(
            f"无法读取 {profile.alias} 的 Windows 凭据。请在 Git Bash 运行 bash sshlab-mcp.sh passwd {profile.alias}。"
        ) from None


def has_password(profile):
    """Return whether Credential Manager has an entry, without reading it back."""
    try:
        api, error = credential_api()
    except ProfileError:
        return None
    try:
        api.CredRead(profile.target, api.CRED_TYPE_GENERIC, 0)
        return True
    except error:
        return False
    except (KeyError, ValueError, AttributeError, TypeError):
        return False


def delete_password(profile):
    """Remove the stored credential for this profile, if present."""
    try:
        api, error = credential_api()
    except ProfileError:
        return False
    try:
        api.CredDelete(profile.target, api.CRED_TYPE_GENERIC, 0)
        return True
    except error:
        return False


def save_password(profile, value, *, replace=False):
    if not value or any(c in value for c in "\0\r\n"):
        raise ProfileError("不接受空密码或多行输入。")
    api, credential_error = credential_api()
    if not replace:
        try:
            api.CredRead(profile.target, api.CRED_TYPE_GENERIC, 0)
        except credential_error as exc:
            if exc.winerror != 1168:
                raise ProfileError("无法检查 Windows 凭据。") from None
        else:
            if password(profile) == value:
                return False
            raise ProfileError("同名 Windows 凭据已存在，未覆盖。")
    try:
        api.CredWrite(
            {
                "Type": api.CRED_TYPE_GENERIC,
                "TargetName": profile.target,
                "UserName": profile.alias,
                "CredentialBlob": value,
                "Persist": api.CRED_PERSIST_LOCAL_MACHINE,
            },
            0,
        )
    except (credential_error, TypeError, ValueError):
        raise ProfileError("Windows 凭据写入失败，请检查权限及密码长度。") from None
    if password(profile) != value:
        raise ProfileError("Windows 凭据回读校验失败。")
    return True


def register_with_password(profile, secret):
    created = save_password(profile, secret)
    try:
        register(profile)
    except Exception:
        if (
            created
            and (not CONFIG.exists() or profile.alias not in load()[1])
            and password(profile) == secret
        ):
            api, _ = credential_api()
            api.CredDelete(profile.target, api.CRED_TYPE_GENERIC, 0)
        raise


def listing():
    active, entries = load()
    return {
        "active_server": active,
        "servers": [
            {
                "server_id": p.alias,
                "name": p.name or p.alias,
                "active": p.alias == active,
                **({"permissions": list(p.permissions)} if p.project else {}),
            }
            for p in entries.values()
        ],
    }
