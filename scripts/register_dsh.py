"""Generate a local DSH bundle for sshlab-mcp and optionally install it."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "dsh" / "sshlab-mcp"
BUNDLE = ROOT / ".runtime" / "dsh-sshlab-mcp"
POINTER = Path.home() / ".sshlab-mcp" / "dsh.json"
PROFILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
REQUIRED = (
    "package.json",
    "index.js",
    "client.js",
    "bootstrap.mjs",
    "setup-lock.mjs",
    "cordis.patch.yml",
    "locale/en.json",
    "locale/zh.json",
    "icon.svg",
)


def registration(folder, python=None):
    folder = Path(folder).resolve()
    entry = folder / "src" / "launch.py"
    executable = (
        Path(python).expanduser().resolve()
        if python
        else folder / ".venv" / "Scripts" / "python.exe"
    )
    if not executable.is_file() or not entry.is_file():
        raise ValueError("缺少本地 Python 环境或 MCP 入口，请先按 README 安装。")
    return {
        "command": executable.as_posix(),
        "args": ["-I", "-B", "-X", "utf8", entry.as_posix()],
    }


def patch_text(entry):
    def quoted(value):
        return json.dumps(value, ensure_ascii=False)

    lines = [
        "- insert:",
        "    - id: sshlab-mcp-dsh",
        "      name: sshlab-mcp-dsh",
        "      config:",
        "        mcpLogTerminal: false",
        "    - id: sshlab-mcp",
        "      name: '@deepseek-ai/dsh-mcp-client'",
        "      config:",
        "        serverName: sshlab_mcp",
        "        transport: stdio",
        f"        command: {quoted(entry['command'])}",
        "        args:",
        *[f"          - {quoted(arg)}" for arg in entry["args"]],
        "        startupTimeoutMs: 30000",
        "        toolCallTimeoutMs: 180000",
        "        toolLoading: on-demand",
        "        failOnStartupError: false",
    ]
    return "\n".join(lines) + "\n"


def write_pointer(folder, python=None, path=POINTER):
    """Record the interpreter and entry point for the npm-installed bundle."""
    entry = registration(folder, python)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "python": entry["command"],
        "entry": entry["args"][-1],
    }
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return path


def generate(template, folder, destination, python=None):
    template = Path(template)
    destination = Path(destination)
    if any(not (template / name).is_file() for name in REQUIRED):
        raise ValueError("DSH 连接包模板不完整。")
    entry = registration(folder, python)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if (destination / "runtime").exists():
        shutil.rmtree(destination / "runtime")
    shutil.copytree(
        template,
        destination,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("runtime"),
    )
    (destination / "cordis.patch.yml").write_text(patch_text(entry), encoding="utf-8")
    return destination


def install(destination, profile, dsh=None, runner=None):
    if not PROFILE.fullmatch(profile or ""):
        raise ValueError("请指定合法的 DSH profile 名称。")
    executable = dsh or shutil.which("dsh")
    if not executable:
        raise ValueError("找不到 dsh 命令，请先安装 DSH CLI 或使用 --dsh 指定路径。")
    command = [
        executable,
        "plugin",
        "--profile",
        profile,
        "add",
        str(Path(destination).resolve()),
    ]
    run = runner or subprocess.run
    result = run(command, check=False)
    code = getattr(result, "returncode", 0)
    if code:
        raise ValueError(f"dsh plugin add 退出码为 {code}，未完成安装。")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", help="DSH profile 名称，默认读取 DSH_PROFILE。")
    parser.add_argument(
        "--install", action="store_true", help="生成后调用 dsh plugin add 安装。"
    )
    parser.add_argument(
        "--python", help="sshlab-mcp 使用的 Python 解释器，默认仓库内 .venv。"
    )
    parser.add_argument("--dsh", help="dsh 可执行文件路径，默认从 PATH 查找。")
    parser.add_argument(
        "--config-only",
        action="store_true",
        help="只写入 DSH 路径配置，不生成或安装本地连接包。",
    )
    args = parser.parse_args()
    try:
        if args.config_only:
            pointer = write_pointer(ROOT, args.python)
            print(f"已写入 DSH 路径配置：{pointer}")
            print(
                "该路径配置用于源码模式或外部服务；npm 包会优先使用内置运行时并在首次加载时自动配置。"
            )
            return
        destination = generate(TEMPLATE, ROOT, BUNDLE, args.python)
        pointer = write_pointer(ROOT, args.python)
        print(f"已生成 DSH 连接包：{destination}")
        print(f"已写入 DSH 路径配置：{pointer}")
        profile = args.profile or os.getenv("DSH_PROFILE")
        dsh = args.dsh or "dsh"
        if args.install:
            if not profile:
                raise ValueError("请用 --profile 指定 DSH profile。")
            install(destination, profile, args.dsh)
            print(
                f"已安装到 DSH profile {profile}。"
                "重启 DSH 或重新加载配置后确认 mcp__sshlab_mcp__* 工具。"
            )
        else:
            print("未安装。安装命令：")
            print(
                f'  {dsh} plugin --profile {profile or "<profile>"} add "{destination}"'
            )
            print("移动仓库或重建 .venv 后请重新运行本脚本。")
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
