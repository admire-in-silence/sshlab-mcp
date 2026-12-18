"""One-time cleanup of the disabled legacy connector, after successful migration."""

import json
import re
import tomllib

import profiles


def cleanup(profile, *, check=False):
    path = profiles.CONFIG.parent.parent / "config.toml"
    try:
        before = path.read_bytes()
    except FileNotFoundError:
        return False
    except PermissionError:
        raise profiles.ProfileError("读取用户级配置被拒绝，未修改文件。") from None
    cfg = tomllib.loads(before.decode("utf-8-sig"))
    legacy = cfg.get("mcp_servers", {}).get("ssh-server")
    if not legacy or "--password" not in legacy.get("args", []):
        return False
    refuse = "旧配置仍启用、格式已改变或与 Windows 凭据不符，未修改任何内容。"
    if legacy.get("enabled") is not False:
        raise profiles.ProfileError(refuse)
    args = legacy["args"]
    for flag, expected in (
        ("--host", profile.host),
        ("--port", str(profile.port)),
        ("--username", profile.username),
        ("--password", profiles.password(profile)),
    ):
        if args.count(flag) != 1:
            raise profiles.ProfileError(refuse)
        start = args.index(flag)
        if args[start + 1 : start + 2] != [expected]:
            raise profiles.ProfileError(refuse)
        del args[start : start + 2]
    left, section, right = before.partition(b"[mcp_servers.ssh-server]")
    replaced, n = re.subn(
        rb"(?m)^args[ \t]*=[ \t]*\[[^\r\n]*\]",
        lambda _: b"args = " + json.dumps(args, ensure_ascii=False).encode("utf8"),
        right,
        count=1,
    )
    updated = left + section + replaced
    if not section or n != 1 or tomllib.loads(updated.decode("utf-8-sig")) != cfg:
        raise profiles.ProfileError(refuse)
    if check:
        return True
    try:
        profiles.atomic_save(path, updated, before)
    except PermissionError:
        raise profiles.ProfileError(
            "写入用户级配置被拒绝，请检查权限或文件占用。"
        ) from None
    if path.read_bytes() != updated:
        raise profiles.ProfileError("文件校验失败，请检查配置。")
    return True


if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser(prog="sshlab-mcp.sh clean-legacy")
    parser.add_argument("--check", action="store_true", help="仅检查是否需要清理")
    parser.add_argument("--server", default="", help="默认检查当前用户的活动服务器。")
    args = parser.parse_args()
    try:
        profile = profiles.select(args.server)
        changed = cleanup(profile, check=True)
        if args.check:
            print(
                "检测到可清理的旧连接，未修改配置。" if changed else "旧连接无需清理。"
            )
            sys.exit(0)
        if changed:
            with profiles.editing():
                changed = cleanup(profile)
        print(
            "旧连接的地址、端口、用户名和密码已移除，已核对其他配置未变。"
            if changed
            else "旧连接无需清理。"
        )
    except profiles.ProfileError as exc:
        sys.exit(str(exc))
    except PermissionError:
        sys.exit("无法锁定配置或核验结果，请检查配置目录的权限和文件占用。")
    except (OSError, ValueError, KeyError, TypeError):
        sys.exit("清理未完成，请检查旧配置格式或文件权限。")
