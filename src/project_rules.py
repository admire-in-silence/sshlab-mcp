"""Shared identifier, path and permissions validation for project configuration."""

import re
from pathlib import Path, PurePosixPath

CAPABILITIES = ("INDEX", "READ", "DOWNLOAD", "UPLOAD", "SYNC", "EXECUTE")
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
