# 在其他 MCP 客户端中使用

[返回 README](../README.md) · [配置流程](CONFIGURATION.md)

sshlab-mcp 通过 `src/launch.py` 提供标准 stdio MCP 服务。建议各客户端都用 `sshlab_mcp` 作为服务名。客户端展示的工具前缀可能不同，文档使用 `project_list` 等原始工具名。

源码方式先按 [README](../README.md#安装) 准备 Python 3.11 环境并运行 `scripts/verify.py --direct`，再按所用客户端接入。`scripts/register.py --install` 用于自动登记 Codex 的用户配置。使用 DSH 的 npm 插件可直接跳至 [DSH 插件说明](../dsh/sshlab-mcp/README.md)。接入成功后按[配置流程](CONFIGURATION.md)登记服务器和业务项目。

## 通用 stdio 配置

将两处 `<repo>` 换成安装目录的绝对路径，Windows 下使用正斜杠。若已有 `mcpServers`，仅合并其中的 `sshlab_mcp` 条目，保留其他服务。此配置含本机路径，建议放在用户目录。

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

## 通过 MCP 查看和登记配置

连接后可以直接调用以下本机配置工具，不需要先选定项目或服务器：

- `config_status`：查看配置路径、已登记服务器（仅别名、权限、凭据状态）、项目摘要和 `~/.sshlab-mcp/dsh.json` 状态。
- `client_config`：返回当前 `python`、`src/launch.py` 参数、`mcpServers` JSON 和 Codex TOML 片段，方便其他 agent 接入。
- 用 `server_add` 登记服务器别名、主机、端口、用户名和权限到 `servers.toml`。密码由用户在安装目录运行 `bash sshlab-mcp.sh passwd <别名>` 录入，或在 DSH 本机页面设置。
- 用 `project_add` 将项目登记到 `projects.toml`，`servers` 必须引用已登记的别名。

在本机核对并登记 SSH 主机密钥后，用 `server_test(project_id="demo", server_id="lab")` 验证指定项目。

## Codex

仓库提供的脚本会保留已有配置并写入 `~/.codex/config.toml`（设置了 `CODEX_HOME` 时写入其下）：

```bash
.venv/Scripts/python.exe -IB -X utf8 scripts/register.py --install
```

脚本设置 30 秒启动超时和 180 秒工具超时。再次运行时会保留同名但内容不同的配置并提示核对。省略 `--install` 时仅检查登记是否与脚本生成的配置一致。

在业务项目里新开会话后，可让 Codex 列出已读取的项目规则。如果同一目录存在非空的 `AGENTS.override.md`，Codex 会优先读取它。项目约束需合并到实际生效的文件。技能列表里可通过 `$sshlab-mcp` 指定使用模板。详见[项目规则查找顺序](https://developers.openai.com/codex/guides/agents-md/)和[技能目录](https://developers.openai.com/codex/skills/)。

## Antigravity

1. 打开用户级 `~/.gemini/config/mcp_config.json`。在独立 IDE 中也可从 **MCP Servers → Manage MCP Servers → View raw config** 打开。
2. 合并上面的[通用 stdio 配置](#通用-stdio-配置)，确认 `command` 指向本机 Python，`args` 的最后一项指向本机 `src/launch.py`。远端 Python 在登记项目时填写。
3. 保存并重新加载 MCP 服务，在业务项目中调用 `project_list`。已在其他客户端登记过的项目可以直接复用。若列表不同，先核对各客户端启动服务时的 `CODEX_HOME`。
4. 按[项目规则和技能](CONFIGURATION.md#配置项目规则和技能)放置 `AGENTS.md` 和 `SKILL.md`。在 Antigravity CLI 中可用 `/skills reload` 刷新技能列表，在独立 IDE 中从 **Customizations** 检查技能。

客户端菜单或目录布局有变化时，可查阅 Google 的 [MCP 设置](https://antigravity.google/docs/mcp/)、[项目规则](https://antigravity.google/docs/rules/)和[技能目录](https://antigravity.google/docs/skills/)。

## DeepSeek Harness（DSH）

仓库里的 `dsh/sshlab-mcp/` 是 DSH 插件包：除连接 DSH 自带的 `@deepseek-ai/dsh-mcp-client` 外，还提供侧边栏 **SSH 实验环境** 配置页面。推荐在 DSH 的 PTC（`run_code`）模式下使用 sshlab-mcp 工具：按需加载后在一次 PTC 执行中组合调用，避免把 48 个工具全部展开到主对话。可以直接从 npm 安装：

```bash
dsh plugin --profile web add sshlab-mcp-dsh
```

npm 包内置 Python 服务源码和锁定版本的依赖清单，但不含已安装依赖；DSH 首次加载插件时会自动创建 `%USERPROFILE%\.sshlab-mcp\runtime\<版本>\venv`、安装依赖并写入 `%USERPROFILE%\.sshlab-mcp\dsh.json`（需要本机 Python 3.11+，首次联网）。DSH 的 pnpm 默认阻止 `postinstall`，所以由插件加载自动初始化，不需要批准安装脚本。也可以用脚本按本机路径生成连接包，再调用 DSH 官方命令安装：

```bash
.venv/Scripts/python.exe -IB -X utf8 scripts/register_dsh.py --profile web --install
```

省略 `--install` 时只生成 `.runtime/dsh-sshlab-mcp/` 并打印 `dsh plugin --profile <profile> add <目录>` 命令；也可以在 DSH 的 **Plugins → Add plugin** 中选择该目录。需要自定义解释器时传 `--python <路径>`。连接包默认 `toolLoading: on-demand`，48 个工具不会全部进入每次请求，模型通过 `mcp__sshlab_mcp__load_tools` 按需加载；想始终显示全部工具可把生成的 `cordis.patch.yml` 中该行改为 `eager`。

移动仓库或重建 `.venv` 后需要重新运行脚本。使用 npm 安装时无需运行 `register_dsh.py`；如果设置了 `SSHLAB_MCP_PYTHON` / `SSHLAB_MCP_ENTRY`，它们优先于自动解析结果，用于指定外部 sshlab-mcp 服务。DSH 内置运行时会在首次加载时自动初始化，路径配置写入 `~/.sshlab-mcp/dsh.json`，不写入 `.codex`。安装后打开侧边栏 **SSH 实验环境**，可在表格页面中添加或编辑服务器、登记项目、从 `~/.ssh/config` 导入主机、用 Windows 文件夹对话框选择目录、录入 SSH 密码、测试连接和切换默认服务器；浏览器请求经 DSH 登录认证访问本机接口，密码只写入 Windows 凭据管理器。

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
