#!/usr/bin/env bash
# Bash owns the prompt because native Windows Python may see a pipe under Mintty.
set -uo pipefail
set +x
export MSYS2_ARG_CONV_EXCL="*"
base="$(cygpath -am -- "$(dirname -- "${BASH_SOURCE[0]}")")" || exit 1
project=()
if [[ "${1:-}" == --project ]]; then
    [[ $# -ge 2 ]] || { printf '请指定项目标识。\n' >&2; exit 2; }
    project=(--project "$2")
    shift 2
fi
run_global_ssh() {
    "$base/.venv/Scripts/python.exe" -I -B -X utf8 -u "$base/src/cli.py" "${project[@]}" "$@"
}

manage_remote_server() (
    local action="$1" alias="${2:-}" name host port username password confirm
    if [[ "$action" == add || "$action" == passwd ]]; then
        if [[ $# != 2 || ! "$alias" =~ ^[a-z][a-z0-9_-]{0,31}$ ]]; then
            printf '用法：bash sshlab-mcp.sh %s gpu02\n' "$action" >&2
            exit 2
        fi
        if [[ ! -t 0 ]]; then
            printf '请在交互式 Git Bash 中输入，密码不会回显。\n' >&2
            exit 1
        fi
        if [[ "$action" == add ]]; then
            IFS= read -r -p '显示名称（可留空）> ' name || exit 1
            IFS= read -r -p '服务器或跳板机地址 > ' host || exit 1
            IFS= read -r -p '端口 [22] > ' port || exit 1
            IFS= read -r -p '登录用户名 > ' username || exit 1
        fi
        IFS= read -r -s -p "输入 $alias 的 SSH 密码（不回显）> " password || exit 1
        printf '\n'
        IFS= read -r -s -p '再次输入密码 > ' confirm || exit 1
        printf '\n'
        if [[ -z "$password" || "$password" != "$confirm" ]]; then
            printf '密码为空或两次输入不同，未保存。\n' >&2
            exit 1
        fi
        {
            if [[ "$action" == add ]]; then
                builtin printf '%s\n' "$name" "$host" "$port" "$username"
            fi
            builtin printf '%s\n' "$password"
        } | run_global_ssh "$action" "$alias"
    else
        run_global_ssh "$@"
    fi
)

case "${1:-}" in
    add|passwd) manage_remote_server "$@"; exit $? ;;
    servers|test|use|projects|project-add|doctor|index|backup|clean-legacy|calls)
        run_global_ssh "$@"
        exit $?
        ;;
esac

hold=1
args=()
for arg in "$@"; do
    case "$arg" in
        --no-pause) hold=0 ;;
        --once|-1|--follow|-f|--help|-h) hold=0; args+=("$arg") ;;
        *) args+=("$arg") ;;
    esac
done

read_sshlab_mcp_reply() {
    if ! IFS= read -r reply; then
        if [[ -t 1 ]] && { : </dev/tty; } 2>/dev/null; then
            IFS= read -r reply </dev/tty || return 1
        else
            return 1
        fi
    fi
    reply="${reply%$'\r'}"
}

while :; do
    rc=0
    if [[ ! -d "$base" ]]; then
        printf '找不到 Remote SSH 项目目录，请检查脚本位置。\n' >&2
        rc=1
    elif [[ ! -f "$base/.venv/Scripts/python.exe" || ! -f "$base/src/cli.py" || ! -f "$base/src/terminal.py" ]]; then
        printf '缺少本地 Python 环境或终端查看器，请检查脚本同目录的 .venv 和 src。\n' >&2
        rc=1
    else
        run_global_ssh "${args[@]}" || rc=$?
    fi
    (( hold )) || exit "$rc"
    printf '\n按回车关闭，或输入 R 后按回车刷新。 '
    while read_sshlab_mcp_reply; do
        case "$reply" in
            '') exit "$rc" ;;
            [rR]) break ;;
            *) printf '请输入 R 后回车刷新，或直接按回车关闭。 ' ;;
        esac
    done
    [[ "${reply:-}" == [rR] ]] || exit "$rc"
    printf '\n'
done
