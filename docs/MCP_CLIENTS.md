# 在其他 MCP 客户端中使用

[返回 README](../README.md)

sshlab-mcp 通过 `src/launch.py` 提供标准 stdio MCP 服务，所有客户端登记同一个入口即可，不需要为 DSH、Codex 或 Claude Code 维护不同实现。工具名统一为 `mcp__<serverName>__<工具名>`；建议各客户端都把 server 名称设为 `sshlab_mcp`，这样工具名一致为 `mcp__sshlab_mcp__*`。

先按 [README](../README.md) 完成 Python 3.11 虚拟环境安装、SSH 服务器与项目登记，再配置客户端。下面的 `<repo>` 指 sshlab-mcp 的本机安装目录，Windows 下使用正斜杠绝对路径。

## 通用 stdio 配置

```json
{
  "mcpServers": {
    "sshlab_mcp": {
      "command": "<repo>/.venv/Scripts/python.exe",
      "args": [
        "-I",
        "-B",
        "-X",
        "utf8",
        "<repo>/src/launch.py"
      ]
    }
  }
}
```

支持 stdio 传输的 MCP 客户端都可以使用这组 command/args。服务启动时会以当前目录自动匹配已登记项目；跨项目调用时先查 `project_list`，再显式传入 `project_id`。

## Codex

仓库提供的脚本会保留已有配置并写入 `~/.codex/config.toml`（设置了 `CODEX_HOME` 时写入其下）：

```bash
.venv/Scripts/python.exe -IB -X utf8 scripts/register.py --install
```

## DeepSeek Harness（DSH）

仓库里的 `dsh/sshlab-mcp/` 是纯配置 bundle，只插入 DSH 自带的 `@deepseek-ai/dsh-mcp-client`。推荐用脚本按本机路径生成连接包，再调用 DSH 官方命令安装：

```bash
.venv/Scripts/python.exe -IB -X utf8 scripts/register_dsh.py --profile web --install
```

省略 `--install` 时只生成 `.runtime/dsh-sshlab-mcp/` 并打印 `dsh plugin --profile <profile> add <目录>` 命令；也可以在 DSH 的 **Plugins → Add plugin** 中选择该目录。需要自定义解释器时传 `--python <路径>`。连接包默认 `toolLoading: on-demand`，44 个工具不会全部进入每次请求，模型通过 `mcp__sshlab_mcp__load_tools` 按需加载；想始终显示全部工具可把生成的 `cordis.patch.yml` 中该行改为 `eager`。

移动仓库或重建 `.venv` 后需要重新运行脚本。如果通过 npm 安装 `sshlab-mcp-dsh`，先运行 `.venv/Scripts/python.exe -IB -X utf8 scripts/register_dsh.py --config-only`，脚本会把解释器与 `src/launch.py` 路径写入 `~/.sshlab-mcp/dsh.json`，随后 `dsh plugin --profile web add sshlab-mcp-dsh` 即可，无需设置环境变量；已经设置的 `SSHLAB_MCP_PYTHON` / `SSHLAB_MCP_ENTRY` 仍优先于该配置文件。这个路径配置不写入 `.codex` 目录。

## Claude Code

```bash
claude mcp add sshlab_mcp -- \
  "<repo>/.venv/Scripts/python.exe" -I -B -X utf8 "<repo>/src/launch.py"
```

也可以把上面的通用 JSON 配置放进项目级 `.mcp.json` 或用户级 MCP 配置中。

## 共享状态与权限

- 同一 Windows 用户下的所有 MCP 客户端、终端命令和后台 worker 共用 `~/.codex/sshlab-mcp/`（设置 `CODEX_HOME` 时使用其下的 `sshlab-mcp/`）中的项目、服务器、任务、索引和状态，目录名带 `codex` 只是历史名称。服务通过操作系统文件锁和共享 SQLite 协调多进程并发，可以同时连接多个 agent。
- 凭据统一保存在当前 Windows 用户的凭据管理器中；调用日志默认写在 sshlab-mcp 安装目录的 `logs/call-log.jsonl`。连接多个 agent 意味着它们共享同一套项目权限，需要隔离时请使用不同的 Windows 用户或收窄项目权限。
- 当前版本依赖 Windows 凭据管理器和 `pywin32`，入口路径使用 Windows 虚拟环境布局（`.venv/Scripts/python.exe`）。在 Linux/macOS 上运行前需要先完成凭据存储与解释器路径的移植。
