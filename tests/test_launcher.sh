#!/usr/bin/env bash
# Run in Git Bash. Keep the entire test, including the event journal, separate.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
mkdir -p .cache
cache="$(cd .cache && pwd -P)"
work="$(mktemp -d "$cache/remote-launcher.XXXXXXXX")"
clean_remote_launcher_test() {
    local target
    target="$(cd -- "$work" && pwd -P)" || return
    if [[ "$target" == "$cache"/remote-launcher.???????? && "$target" == "$work" ]]; then
        rm -rf -- "$target"
    fi
}
trap clean_remote_launcher_test EXIT
root="$work/测试 项目"
mcp="$root/sshlab-mcp"
mkdir -p "$mcp/.venv/Scripts" "$mcp/src"
cp .venv/Scripts/python.exe "$mcp/.venv/Scripts/"
cp .venv/pyvenv.cfg "$mcp/.venv/"
cp src/{terminal,ledger,watch,profiles,schema,backup,projects,project_rules,configuration,cli,calllog,calllog_view,log_redaction,timings}.py "$mcp/src/"
export CODEX_HOME="$(cygpath -m "$work")"
mkdir -p "$work/sshlab-mcp"
printf '%s\n' 'active_server="lab"' '[servers.lab]' 'host="example.invalid"' 'port=22' 'username="mock"' > "$work/sshlab-mcp/servers.toml"
cp sshlab-mcp.sh "$mcp/"
script="$mcp/sshlab-mcp.sh"
bash -n "$script"
(
    cd "$work"
    export SSHLAB_MCP_CALL_LOG_PATH="$CODEX_HOME/日志 demo.jsonl"
    output="$(bash "$script" calls </dev/null)"
    [[ "$output" == *"尚无记录"* && "$output" != *"按回车"* ]]
    printf '%s\n' '{"tool":"workspace_status","ts":1,"ok":true,"duration_ms":1,"args":{"path":"中文.py"},"result":{}}' '{"tool":"job_list","ts":2,"ok":true,"duration_ms":2}' > "日志 demo.jsonl"
    output="$(bash "$script" calls -n 1 --tool workspace </dev/null)"
    [[ "$output" == *"workspace_status"* && "$output" == *"中文.py"* && "$output" != *"job_list"* ]]
    output="$(bash "$script" --project demo calls -n 1 --json </dev/null 2>notice.txt)"
    [[ "$output" == "$(tail -n 1 "日志 demo.jsonl")" && "$(cat notice.txt)" == *"日志:"* ]]
    [[ "$(bash "$script" calls --help)" == *"--from-start"* ]]
)
printf 'OK  未登记目录可查看调用记录，支持筛选、中文、JSON，直接退出。\n'
cd -- "$root"
bash "$script" project-add demo --server lab --root /srv/demo --python /usr/bin/python3 >/dev/null
grep -Fq 'remote_root = "/srv/demo"' "$work/sshlab-mcp/projects.toml"
grep -Fq 'python = "/usr/bin/python3"' "$work/sshlab-mcp/projects.toml"
[[ "$(bash "$script" projects)" == *"demo"* ]]
( cd "$work" && bash "$script" --project demo --once ) | grep -q '当前没有正在运行'
printf 'OK  登记时保留 Linux 路径，允许从其他目录按项目编号查询。\n'
# Delayed input also detects immediate exits, which would skip both refreshes.
output="$( { sleep 1; printf 'z\nr\r\nR\n\n'; } | bash "$script" )"
[[ "$(grep -c '当前没有正在运行' <<<"$output")" == 3 ]]
[[ "$(grep -c '按回车关闭，或输入' <<<"$output")" == 3 ]]
[[ "$output" == *'请输入 R'* ]]
printf 'OK  无进程时保留窗口，输入错误不会退出，r/R 均可刷新，按回车关闭。\n'

for flag in --once --no-pause --help; do
    output="$(bash "$script" "$flag" </dev/null)"
    [[ "$output" != *'按回车关闭，或输入'* ]]
    if [[ "$flag" == --help ]]; then
        [[ "$output" == *'--no-pause'* ]]
    else
        [[ "$output" == *'当前没有正在运行'* ]]
    fi
done
printf 'OK  查询、跳过暂停、帮助参数。\n'

# Use a simulated local monitor, with no network or external dependencies.
printf 'def alive(db, kind): return True\n' >"$mcp/src/background.py"
(
    cd -- "$mcp/src"
    ../.venv/Scripts/python.exe -X utf8 -c '
from ledger import Ledger
from watch import watch
import projects
projects.PROJECT.set(projects.catalog()["demo"])
db = Ledger()
watch(db, "e"*32)
db.record("e"*32, "running", {"gpus": "2"})
'
)
(
    cd -- "$mcp/src"
    ../.venv/Scripts/python.exe -X utf8 -c '
import time
from ledger import Ledger
import projects
projects.PROJECT.set(projects.catalog()["demo"])
time.sleep(2)
Ledger().record("e"*32, "succeeded", {"returncode": 0}, finish=True,
                event=("exit", "训练进程正常结束", "退出码 0"))
'
) &
producer=$!
output="$(printf '\n' | bash "$script")"
wait "$producer"
[[ "$output" == *'未完成，请等待'*'训练中'*'训练进程正常结束'*'退出码 0'*'按回车关闭'* ]]
[[ "$(grep -c '训练进程正常结束' <<<"$output")" == 1 ]]
printf 'OK  未完成时等待，结束后只显示一次退出结果，并保留回车提示。\n'

output="$(bash "$script" backup --all)"
[[ "$output" == *'已备份'*'完整性和外键检查通过'* ]]
printf 'OK  备份导出经过校验的本机状态库和独立的连接配置。\n'

rm -- "$mcp/src/terminal.py"
rc=0
output="$(printf '\n' | bash "$script" 2>&1)" || rc=$?
[[ "$rc" == 1 && "$output" == *'缺少本地'*'按回车关闭'* ]]
printf 'OK  缺少本地组件时显示错误，按回车后才退出。\n'
