"""Register the stdio service in user config without rewriting unrelated settings."""

import argparse
import json
import sys
import time
import tomllib
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import profiles
import projects


def registration(folder):
    python = folder / ".venv" / "Scripts" / "python.exe"
    entry = folder / "src" / "launch.py"
    if not python.is_file() or not entry.is_file():
        raise ValueError("缺少全局入口或独立 Python 环境。")
    return {
        "command": python.as_posix(),
        "args": ["-I", "-B", "-X", "utf8", entry.as_posix()],
        "startup_timeout_sec": 30,
        "tool_timeout_sec": 180,
        "enabled": True,
    }


def update(original, desired):
    old = tomllib.loads((original or b"").decode("utf-8-sig"))
    current = old.get("mcp_servers", {}).get("sshlab_mcp")
    if current is not None:
        if current != desired:
            raise ValueError("已有同名用户配置，已保留。请先确认其用途。")
        return original
    block = ["", "[mcp_servers.sshlab_mcp]"]
    block.extend(
        f"{key} = {json.dumps(value, ensure_ascii=False)}"
        for key, value in desired.items()
    )
    sep = "\r\n" if b"\r\n" in (original or b"") else "\n"
    raw = (original or b"") + sep.join([*block, ""]).encode()
    old.setdefault("mcp_servers", {})["sshlab_mcp"] = desired
    if tomllib.loads(raw.decode("utf-8-sig")) != old:
        raise ValueError("合并校验失败，已保留原配置。")
    return raw


def install(path, folder, backup_dir):
    if (
        path.resolve() != path
        or path.is_symlink()
        or backup_dir.resolve() != backup_dir
    ):
        raise ValueError("请使用本机真实文件。")
    original = path.read_bytes() if path.exists() else None
    updated = update(original, registration(folder))
    if updated == original:
        return "已确认用户级 sshlab_mcp 配置，无需重复写入。"
    if original is not None:
        backup_dir.mkdir(exist_ok=True, parents=True)
        stamp = time.strftime("before-global-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
        backup = backup_dir / (stamp + ".toml")
        with backup.open("xb") as f:
            f.write(original)
        if backup.read_bytes() != original:
            raise ValueError("用户配置备份校验失败。")
    profiles.atomic_save(path, updated, original)
    if path.read_bytes() != updated:
        raise ValueError("配置在登记时发生变化，请重新核对。")
    return "已登记用户级 sshlab_mcp，保留原有配置。"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--install", action="store_true", help="备份并写入本机用户配置。"
    )
    args = parser.parse_args()
    folder = ROOT
    path = projects.HOME.parent / "config.toml"
    try:
        if not args.install:
            original = path.read_bytes() if path.exists() else None
            if original != update(original, registration(folder)):
                raise ValueError(
                    "尚未登记。运行 scripts/register.py --install 完成登记。"
                )
            print("用户级 sshlab_mcp 配置正确。")
        else:
            with profiles.editing():
                print(install(path, folder, projects.HOME / "backups"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeError):
        sys.exit("无法安全访问用户配置，请核查本机配置格式或权限。")
    except (profiles.ProfileError, ValueError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
