"""Validated user-owned project bindings. Never load settings from the working tree."""

import hashlib
import json
import os
import re
import tomllib
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath
from types import MappingProxyType

HOME = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex") / "sshlab-mcp"
REGISTRY = HOME / "projects.toml"
CAPABILITIES = ("INDEX", "READ", "DOWNLOAD", "UPLOAD", "SYNC", "EXECUTE")
PROJECT = ContextVar("ssh_project", default=None)
START = Path.cwd().resolve()
DEFAULT_EXT = (
    ".py",
    ".sh",
    ".json",
    ".toml",
    ".yaml",
    ".yml",
    ".txt",
    ".md",
    ".cpp",
    ".h",
    ".cu",
    ".c",
    ".hpp",
    ".cuh",
    ".rs",
    ".go",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".css",
    ".html",
    ".vue",
    ".java",
    ".kt",
    ".sql",
    ".r",
    ".jl",
    ".lua",
    ".cmake",
    ".proto",
    ".ini",
    ".cfg",
    ".ipynb",
)
PROTECTED = {
    "envs",
    "venv",
    "wheels",
    "__pycache__",
    "node_modules",
    "cache",
    "conda_pkgs",
    "data",
    "datasets",
    "pretrained",
    "runs",
    "experiments",
    "results",
    "weights",
    "logs",
    "checkpoints",
    "uploads",
    "backups",
    "tmp",
    "tb_logger",
    "build",
    "dist",
}


class ProjectError(RuntimeError):
    pass


def identifier(value):
    if (
        not isinstance(value, str)
        or not re.fullmatch("[a-z][a-z0-9_-]{0,31}", value)
        or Path(value).is_reserved()
    ):
        raise ProjectError("请使用小写字母开头的项目或分组标识，长度不超过 32。")
    return value


def relative(value, *, dot=False, code=False):
    if not isinstance(value, str) or not value or not value.isprintable():
        raise ProjectError("项目路径无效。")
    p = PurePosixPath(value)
    if (
        p.is_absolute()
        or (not dot and not p.parts)
        or value != p.as_posix()
        or any(ch in value for ch in '\\:*?"<>|')
        or any(
            x.startswith(".") or x.endswith((" ", ".")) or Path(x).is_reserved()
            for x in p.parts
        )
        or (code and any(x.lower() in PROTECTED for x in p.parts))
    ):
        raise ProjectError("请使用规范的相对目录，避开隐藏、保留和受保护目录。")
    return value


def absolute(value, *, interpreter=False):
    if (
        not isinstance(value, str)
        or not value
        or not value.isprintable()
        or len(value.encode("utf8")) > 512
    ):
        raise ProjectError("远端路径无效。")
    p = PurePosixPath(value)
    if (
        p.anchor != "/"
        or len(p.parts) < 2
        or p.as_posix() != value
        or "\\" in value
        or any(x in (".", "..") for x in p.parts)
        or (
            not interpreter
            and p.parts[1]
            in {
                "etc",
                "sys",
                "proc",
                "dev",
                "bin",
                "sbin",
                "usr",
                "boot",
                "lib",
                "lib64",
                "run",
            }
        )
        or (not interpreter and len(p.parts) == 2 and p.parts[1] in {"root", "var"})
        or (interpreter and not re.fullmatch(r"python(?:3(?:\.\d+)?)?", p.name))
    ):
        raise ProjectError("请指定远端项目绝对路径和 Python 解释器绝对路径。")
    return value


def local_root(value):
    if (
        not isinstance(value, str)
        or not value.isprintable()
        or value.startswith(("//", "\\\\"))
    ):
        raise ProjectError("请登记本机项目目录。")
    path = Path(value)
    if (
        not path.is_absolute()
        or path.parent == path
        or ".." in path.parts
        or any(
            x.endswith((" ", "."))
            or Path(x).is_reserved()
            or any(c in x for c in ':*?"<>|')
            for x in path.parts[1:]
        )
    ):
        raise ProjectError("请指定规范的本机项目绝对路径，不支持链接或磁盘根目录。")
    return path


def strings(values, check):
    if not isinstance(values, (tuple, list)) or len(values) > 128:
        raise ProjectError("项目设置应为数组。")
    out = tuple(check(x) for x in values)
    if len(set(out)) != len(out):
        raise ProjectError("项目配置中有重复条目。")
    return out


def inside(path, root):
    return root == "." or path == root or path.startswith(root + "/")


def joined(prefix, name):
    return (PurePosixPath(prefix) / name).as_posix()


def paths(items):
    return tuple(x + "/" for x in items)


def subset(items):
    if not set(items) <= set(CAPABILITIES):
        raise ProjectError("无效的项目权限。")
    return items


def _ext(value):
    if not isinstance(value, str) or not re.fullmatch(r"\.[a-z0-9_+-]{1,16}", value):
        raise ProjectError("扩展名应为 .py 等小写后缀。")
    if value in {
        ".pem",
        ".key",
        ".env",
        ".pfx",
        ".p12",
        ".exe",
        ".dll",
        ".zip",
        ".pt",
        ".pth",
        ".ckpt",
        ".bin",
        ".onnx",
        ".pkl",
        ".safetensors",
    }:
        raise ProjectError("不要将凭据、程序或大文件加入代码同步类型。")
    return value


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    local: Path = field(repr=False)
    root: str = field(repr=False)
    python: str = field(repr=False)
    groups: dict
    primary: str
    servers: tuple
    permissions: tuple
    state: Path = field(repr=False)
    uploads: str
    datasets: str
    runs: str
    evaluations: str
    experiments: str
    results: str
    local_files: tuple
    downloads: tuple
    external: tuple = field(repr=False)
    special: str
    train_entry: str
    extensions: tuple
    targets: dict = field(repr=False)
    legacy: bool
    version: str

    @property
    def sources(self):
        return tuple(remote for local, remote in self.groups.values())

    @property
    def code(self):
        return self.groups[self.primary][1]

    @property
    def outputs(self):
        return tuple(x for x in (self.runs, self.evaluations, self.experiments) if x)

    @property
    def defaults(self):
        items = {key: (remote, "code", {}) for key, (_, remote) in self.groups.items()}
        if self.datasets:
            items["datasets"] = (self.datasets, "top", {"max_depth": 1})
        for key in ("runs", "experiments", "evaluations", "uploads"):
            if getattr(self, key):
                items[key] = (getattr(self, key), "managed", {})
        return items

    def target(self, alias):
        root, python, grants = self.targets.get(
            alias, (self.root, self.python, self.permissions)
        )
        return root, python, tuple(p for p in self.permissions if p in grants)

    def remote_rules(self):
        return {
            "sources": self.sources,
            "special": self.special,
            "code": self.code,
            "datasets": self.datasets,
            "uploads": self.uploads,
            "downloads": paths(self.downloads),
            "extensions": self.extensions,
            "protected": tuple(sorted(PROTECTED)),
            "outputs": self.outputs,
            "index_extensions": tuple(
                sorted(set(self.extensions) | {".c", ".hpp", ".cuh"})
            ),
        }

    def check(self):
        # Validate only the chosen project. An offline disk must not block others.
        try:
            if not self.local.is_dir() or self.local.resolve() != self.local:
                raise ProjectError("项目目录缺失或已变更，请核对本机项目登记。")
            if self.state.resolve() != self.state:
                raise ProjectError("状态目录不能是链接。")
            if self.legacy and not self.state.is_dir():
                raise ProjectError("原项目状态目录缺失，请核对项目路径和历史备份。")
        except OSError:
            raise ProjectError("请检查所选项目和状态目录是否可用。") from None
        return self


def parse(key, spec):
    identifier(key)
    keys = {
        "local_root",
        "remote_root",
        "python",
        "groups",
        "name",
        "primary",
        "servers",
        "permissions",
        "uploads",
        "datasets",
        "runs",
        "evaluations",
        "experiments",
        "results",
        "local_files",
        "downloads",
        "external_inputs",
        "search_python_only",
        "train_entry",
        "extensions",
        "targets",
        "v21_state",
    }
    if (
        not isinstance(spec, dict)
        or set(spec) - keys
        or not {"local_root", "remote_root", "python"} <= spec.keys()
    ):
        raise ProjectError(
            "项目字段缺失或不受支持，请对照 examples/projects.example.toml。"
        )
    name = spec.get("name", key)
    if (
        not isinstance(name, str)
        or not name.strip()
        or not name.isprintable()
        or len(name) > 100
    ):
        raise ProjectError("请设置有效的项目显示名。")
    local = local_root(spec["local_root"])
    root, python = (
        absolute(spec["remote_root"]),
        absolute(spec["python"], interpreter=True),
    )
    allowed = strings(spec.get("servers", []), identifier)
    perms = subset(
        strings(
            spec.get("permissions", ["INDEX", "READ"]),
            lambda x: x if isinstance(x, str) else "",
        )
    )
    groups = {}
    raw = spec.get("groups", {"src": [".", "src"]})
    if not isinstance(raw, dict) or not raw:
        raise ProjectError("请至少配置一个代码分组。")
    for group, pair in raw.items():
        if (
            identifier(group)
            in {"datasets", "runs", "experiments", "evaluations", "uploads"}
            or not isinstance(pair, list)
            or len(pair) != 2
        ):
            raise ProjectError("请为每组配置本地和远端的相对路径，并避开系统工作区名。")
        a, b = (relative(x, dot=True, code=True) for x in pair)
        if any(old[1] == b for old in groups.values()):
            raise ProjectError("重复的代码目录映射。")
        groups[group] = (a, b)
    primary = identifier(spec.get("primary", next(iter(groups))))
    if primary not in groups:
        raise ProjectError("默认分组不在项目内。")
    uploads = relative(spec.get("uploads", "uploads"))
    runs = relative(spec.get("runs", "runs"))
    results = relative(spec.get("results", "remote_results"))

    def optional_path(k, default=""):
        value = spec.get(k, default)
        return "" if value == "" else relative(value)

    datasets = optional_path("datasets")
    evaluations = optional_path("evaluations", "evaluations")
    experiments = optional_path("experiments")
    special = optional_path("search_python_only")
    train = optional_path("train_entry")
    if (train and (not experiments or not train.endswith(".py"))) or any(
        n and not any(inside(n, b) for a, b in groups.values())
        for n in (special, train)
    ):
        raise ProjectError("源码例外或训练入口须在已登记的代码目录内。")
    dirs = [x for x in (uploads, runs, datasets, evaluations, experiments) if x]
    if any(
        inside(a, b) for i, a in enumerate(dirs) for j, b in enumerate(dirs) if i != j
    ) or any(
        any(
            part.lower()
            in {
                "envs",
                "venv",
                "wheels",
                "backups",
                "conda_pkgs",
                "cache",
                "pretrained",
            }
            for part in PurePosixPath(d).parts
        )
        for d in (uploads, runs)
    ):
        raise ProjectError("数据、传输和运行目录必须分开，请保护原始数据和已有环境。")
    if any(inside(b, q) for _, b in groups.values() for q in dirs):
        raise ProjectError("代码分组不能指向数据、上传或产物目录。")
    local_files = strings(
        spec.get(
            "local_files",
            list(dict.fromkeys(["data", "weights", "uploads", "runs", results])),
        ),
        relative,
    )
    if results not in local_files:
        local_files += (results,)
    downloads = strings(
        spec.get("downloads", list(dict.fromkeys([*dirs, "pretrained"]))), relative
    )
    external = tuple(
        p.as_posix() for p in strings(spec.get("external_inputs", []), local_root)
    )
    extensions = strings(spec.get("extensions", DEFAULT_EXT), _ext)
    targets = {}
    if not isinstance(spec.get("targets", {}), dict):
        raise ProjectError("无效的服务器覆盖设置。")
    for alias, data in spec.get("targets", {}).items():
        identifier(alias)
        if (
            allowed
            and alias not in allowed
            or not isinstance(data, dict)
            or set(data) - {"remote_root", "python", "permissions"}
        ):
            raise ProjectError("服务器覆盖设置需属于当前项目。")
        grants = subset(
            strings(
                data.get("permissions", perms),
                lambda x: x if isinstance(x, str) else "",
            )
        )
        if set(grants) - set(perms):
            raise ProjectError("服务器覆盖设置不能扩大项目权限。")
        targets[alias] = (
            absolute(data.get("remote_root", root)),
            absolute(data.get("python", python), interpreter=True),
            grants,
        )
    legacy = "v21_state" in spec
    state = HOME / "state" / key
    if legacy:
        sub = spec["v21_state"]
        if not isinstance(sub, str) or not sub.endswith("/.runtime"):
            raise ProjectError("旧状态库位置无效。")
        state = local / relative(sub.removesuffix("/.runtime")) / ".runtime"
    version = hashlib.sha256(
        json.dumps([key, spec, primary], sort_keys=True).encode()
    ).hexdigest()
    return Project(
        key,
        name,
        local,
        root,
        python,
        MappingProxyType(groups),
        primary,
        allowed,
        perms,
        state,
        uploads,
        datasets,
        runs,
        evaluations,
        experiments,
        results,
        local_files,
        downloads,
        external,
        special,
        train,
        extensions,
        MappingProxyType(targets),
        legacy,
        version,
    )


def decode(raw):
    try:
        cfg = tomllib.loads(raw.decode("utf-8-sig"))
        if set(cfg) - {"projects", "compatibility"} or not isinstance(
            cfg.get("projects"), dict
        ):
            raise ProjectError("请在 projects.toml 中登记项目。")
        compat(cfg)
        items = {key: parse(key, value) for key, value in cfg["projects"].items()}
        if (
            len({p.local for p in items.values()}) != len(items)
            or sum(p.legacy for p in items.values()) > 1
        ):
            raise ProjectError("重复的本机项目目录或旧版绑定。")
        return items
    except (ValueError, TypeError, UnicodeError, KeyError, OSError, RuntimeError) as e:
        if isinstance(e, ProjectError):
            raise
        raise ProjectError("本机 projects.toml 格式或路径无效。") from None


@lru_cache(maxsize=4)
def _catalog(home, raw):
    # Parsing derives state paths from HOME. Never expose the cached mapping.
    return decode(raw)


def catalog():
    try:
        if REGISTRY.is_symlink() or REGISTRY.resolve() != REGISTRY:
            raise ProjectError("请使用用户目录中的真实配置文件。")
        return _catalog(HOME, REGISTRY.read_bytes()).copy()
    except FileNotFoundError:
        return {}
    except OSError:
        raise ProjectError("无法读取本机 projects.toml。") from None


def compat(cfg):
    if "compatibility" not in cfg:
        return []
    options = cfg["compatibility"]
    if not isinstance(options, dict) or set(options) != {"credential_salt"}:
        raise ProjectError("无效的旧凭据兼容设置。")
    values = options["credential_salt"]
    if not isinstance(values, list) or len(values) != 2:
        raise ProjectError("请保留旧版凭据的身份参数。")
    return [absolute(values[0]), absolute(values[1], interpreter=True)]


def credential_salt():
    try:
        return compat(tomllib.loads(REGISTRY.read_text("utf-8-sig")))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        raise ProjectError("无法读取本机凭据兼容设置。") from None


def choose(items, project_id="", cwd=None):
    if project_id:
        p = items.get(identifier(project_id))
        if not p:
            raise ProjectError(
                "项目未登记。请用 project_list 或 sshlab-mcp.sh projects 查看项目。"
            )
        return p
    here = (Path(cwd) if cwd is not None else START).resolve()
    matches = [p for p in items.values() if here.is_relative_to(p.local)]
    return max(matches, key=lambda p: len(p.local.parts), default=None)


def require(project):
    if project is None:
        raise ProjectError(
            "当前目录未绑定项目。请先调用 project_list，传入已登记的 project_id，或用 sshlab-mcp.sh project-add 登记。"
        )
    return project.check()


def current():
    return require(PROJECT.get())


@contextmanager
def bind(p):
    key = PROJECT.set(p)
    try:
        yield
    finally:
        PROJECT.reset(key)


def verify(p):
    if p:
        picked = choose(catalog(), p.id)
        if picked != p:
            raise ProjectError("项目设置已变更，请重新确认项目及服务器。")
        require(p)


def listing(project_id=""):
    items = catalog()
    selected = choose(items, project_id)
    data = {
        "project_id": selected.id if selected else "",
        "projects": [{"project_id": p.id, "name": p.name} for p in items.values()],
    }
    if selected:
        p = selected
        data.update(
            primary=p.primary,
            groups={k: {"local": a, "remote": b} for k, (a, b) in p.groups.items()},
            servers=list(p.servers) or "all",
            permissions=list(p.permissions),
            uploads=p.uploads,
            results=p.results,
            workspaces=list(p.defaults),
        )
    else:
        data["hint"] = (
            "Choose project_id for each operation. Register a new folder locally with sshlab-mcp.sh project-add."
        )
    return data
