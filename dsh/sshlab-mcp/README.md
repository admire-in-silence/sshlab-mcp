# sshlab-mcp DSH connection bundle

这是一个纯配置的 DeepSeek Harness 组合包（bundle）：`cordis.patch.yml` 插入 DSH 自带的 `@deepseek-ai/dsh-mcp-client`，通过 stdio 连接本机的 sshlab-mcp 服务。它不包含 Python 服务本身，也不会在安装时执行构建脚本。

## 从 npm 安装

npm 包只提供 DSH 连接配置。使用前先按主仓库 README 安装 sshlab-mcp 的 Python 环境、登记服务器和项目，然后在仓库目录执行一次：

```bash
.venv/Scripts/python.exe -IB -X utf8 scripts/register_dsh.py --config-only
```

它会把本机解释器与 `src/launch.py` 的路径写入 `~/.sshlab-mcp/dsh.json`（Windows 为 `%USERPROFILE%\.sshlab-mcp\dsh.json`），不写 `.codex` 目录。然后安装：

```bash
dsh plugin --profile web add sshlab-mcp-dsh
```

安装后不需要手动设置环境变量。如果环境中已经存在 `SSHLAB_MCP_PYTHON` 或 `SSHLAB_MCP_ENTRY`，它们仍然优先于 `dsh.json`。桌面版 DSH 如果从图标启动，需要重启 DSH 使其重新加载插件和配置；移动仓库或重建 `.venv` 后重新执行 `--config-only`。安装后可用 `mcp__sshlab_mcp__load_tools` 加载并调用 `project_list` 验证。

## 在本地仓库安装（源码用户）

在 sshlab-mcp 仓库中完成 Python 环境安装和项目登记后运行：

```bash
.venv/Scripts/python.exe -IB -X utf8 scripts/register_dsh.py --profile web --install
```

脚本会生成写有绝对路径的本地连接包到 `.runtime/dsh-sshlab-mcp/`，同时更新 `~/.sshlab-mcp/dsh.json`，再调用官方 `dsh plugin --profile <profile> add <目录>`。移动仓库或重建虚拟环境后重新运行即可。

## 环境变量覆盖

如果不使用 `dsh.json`，也可以直接设置环境变量：

```powershell
$env:SSHLAB_MCP_PYTHON = "<仓库>/.venv/Scripts/python.exe"
$env:SSHLAB_MCP_ENTRY  = "<仓库>/src/launch.py"
```

## 行为说明

- 工具名统一为 `mcp__sshlab_mcp__*`。44 个工具默认 `toolLoading: on-demand`，模型用 `mcp__sshlab_mcp__load_tools` 按需加载；需要全部常驻时把该行改为 `eager` 或删除。
- `toolCallTimeoutMs: 180000` 对应现有 Codex 注册中的 180 秒工具超时；SSH 传输较慢时可按需调大。
- 凭据保存在 Windows 凭据管理器中，调用日志默认写在 sshlab-mcp 安装目录的 `logs/call-log.jsonl`，不会写入仓库。
- 关闭或移除 bundle 会移除这些工具，不影响 sshlab-mcp 的项目配置和后台任务记录。

## 许可证

本项目采用 Apache License 2.0，版权署名见 `NOTICE`，完整条款见 `LICENSE`。
