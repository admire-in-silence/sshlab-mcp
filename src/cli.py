"""Local CLI. Keep the caller's working directory for project discovery."""

import argparse
import runpy
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import profiles
import projects


def add_project(argv):
    parser = argparse.ArgumentParser(
        prog="sshlab-mcp.sh project-add",
        description="登记本机项目。默认只读，不连接 SSH。",
    )
    parser.add_argument("id")
    parser.add_argument("--local", default=str(Path.cwd()))
    parser.add_argument("--root", required=True, help="远端项目根目录")
    parser.add_argument("--python", required=True, help="远端 Python 的绝对路径")
    parser.add_argument(
        "--server", required=True, action="append", help="允许的服务器，可重复指定"
    )
    parser.add_argument("--group", default="src")
    parser.add_argument("--local-code", default=".")
    parser.add_argument("--remote-code", default="src")
    parser.add_argument("--datasets", default="")
    parser.add_argument("--name", default="")
    parser.add_argument(
        "--allow", choices=projects.CAPABILITIES, action="append", default=[]
    )
    args = parser.parse_args(argv)
    import configuration

    try:
        result = configuration.add_project(
            args.id,
            args.local,
            args.root,
            args.python,
            args.server,
            args.name,
            args.group,
            args.local_code,
            args.remote_code,
            args.datasets,
            args.allow,
        )
    except (projects.ProjectError, profiles.ProfileError) as exc:
        parser.error(str(exc))
    print(
        f"已登记 {result['project_id']}，仅修改本机项目配置。权限 {' '.join(result['permissions'])}"
    )


def main(argv):
    selected = ""
    if argv[:1] == ["--project"]:
        if len(argv) < 2:
            raise projects.ProjectError("--project 后需要项目标识。")
        selected = projects.identifier(argv[1])
        argv = argv[2:]
    action = argv[0] if argv else ""
    if action == "project-add":
        if selected:
            raise projects.ProjectError("请使用 project-add 项目标识。")
        return add_project(argv[1:])
    if action == "projects":
        if len(argv) > 1:
            raise projects.ProjectError("用 --project 标识 projects 指定项目。")
        info = projects.listing(selected)
        for p in info["projects"]:
            print(
                "*" if p["project_id"] == info["project_id"] else " ",
                p["project_id"],
                p["name"],
            )
        if not info["project_id"]:
            print(
                "当前目录未绑定。可指定 --project 项目标识，或运行 project-add --help。"
            )
        else:
            for k, v in info["groups"].items():
                print(f"  {k}   {v['local']}  →  {v['remote']}")
        return
    if action in ("add", "passwd", "clean-legacy", "calls"):
        p = None
    else:
        p = projects.choose(projects.catalog(), selected)
    if action not in (
        "servers",
        "add",
        "passwd",
        "clean-legacy",
        "calls",
        "--help",
        "-h",
    ):
        projects.require(p)
    if action in ("servers", "test", "use", "add", "passwd"):
        script = "manage"
    elif action == "calls":
        script = "calllog"
        argv = argv[1:]
    elif action in ("doctor", "index"):
        script = "diagnostics"
    elif action in ("backup", "clean-legacy"):
        script = "backup" if action == "backup" else "cleanup_legacy"
        argv = argv[1:]
    else:
        script = "terminal"
    path = HERE / (script + ".py")
    if not path.is_file():
        raise projects.ProjectError("缺少本地组件，请检查全局 MCP 安装目录。")
    with projects.bind(p):
        sys.argv = [str(path), *argv]
        runpy.run_path(str(path), run_name="__main__")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (projects.ProjectError, profiles.ProfileError) as e:
        sys.exit(str(e))
    except OSError:
        sys.exit("请核对本地文件、目录和权限。")
