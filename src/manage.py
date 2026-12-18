"""Git Bash front end. Secrets come from a hidden prompt over a pipe, never argv."""

import argparse
import sys

import profiles


def receive():
    raw = sys.stdin.buffer.readline()
    if not raw.endswith(b"\n"):
        raise profiles.ProfileError("输入已取消，未保存。")
    return raw[:-1].removesuffix(b"\r").decode("utf8")


def main():
    parser = argparse.ArgumentParser(prog="sshlab-mcp.sh")
    parser.add_argument("command", choices=["servers", "test", "use", "add", "passwd"])
    parser.add_argument("alias", nargs="?", default="")
    args = parser.parse_args()
    action = args.command
    alias = args.alias
    try:
        if action == "servers":
            if alias:
                parser.error("servers 无需指定别名。")
            for row in profiles.listing()["servers"]:
                print(
                    f"{'*' if row['active'] else ' '} {row['server_id']}  {row['name']}"
                )
            print("* 为默认服务器。")
            return
        if action != "test":
            profiles.check_alias(alias)
        if action == "add":
            name, host, port, username = [receive().strip() for _ in range(4)]
            profile = profiles.Profile(
                alias, host, int(port or "22"), username, name or alias
            )
            if profiles.CONFIG.exists() and alias in profiles.load()[1]:
                raise profiles.ProfileError(
                    "该别名已存在，请另选别名或使用 passwd 更新密码。"
                )
            profiles.register_with_password(profile, receive())
            print(
                f"已添加 {alias}，密码已保存在 Windows 凭据管理器。用 project-add 登记项目或将别名加入现有项目后，可用 test {alias} 验证。"
            )
        elif action == "passwd":
            profile = profiles.select(alias)
            profiles.save_password(profile, receive(), replace=True)
            print(
                f"已更新 {profile.alias} 的本机凭据，未修改服务器密码。下次新建连接时生效。"
            )
        else:
            from connections import check

            data = check(alias, switch=action == "use")
            print(
                f"SSH 连接成功  {data['server_id']}  {data['root']}  GPU 数量 {len(data.get('gpu', []))}"
            )
            if data["switched"]:
                print("已切换默认服务器。原有任务和监控继续使用各自的服务器。")
    except (profiles.ProfileError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    except (OSError, ValueError):
        parser.exit(1, "配置、端口或文件权限异常，请检查输入。默认服务器未切换。\n")


if __name__ == "__main__":
    main()
