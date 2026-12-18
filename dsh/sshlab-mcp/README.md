# sshlab-mcp DSH connection bundle

这是一个纯配置的 DeepSeek Harness 组合包（bundle）：`cordis.patch.yml` 插入 DSH 自带的 `@deepseek-ai/dsh-mcp-client`，通过 stdio 连接本机的 sshlab-mcp 服务。它不包含 Python 服务本身，也不会在安装时执行构建脚本。

## 从 npm 安装

npm 包只提供 DSH 连接配置。使用前需要先按主仓库 README 安装 sshlab-mcp 的 Python 环境、登记服务器与项目，并设置两个环境变量指向本机安装：

```powershell
$env:SSHLAB_MCP_PYTHON = "<仓库>/.venv/Scripts/python.exe"
$env:SSHLAB_MCP_ENTRY  = "<仓库>/src/launch.py"
dsh plugin --profile web add sshlab-mcp-dsh
```

桌面版 DSH 如果从图标启动，不会继承终端里临时设置的环境变量；请把它们设置为用户/系统环境变量并重启 DSH，或从已设置变量的终端启动。安装后可用 `mcp__sshlab_mcp__load_tools` 加载并调用 `project_list` 验证。

如果还没有 npm 包，可以在本仓库的 `dsh/sshlab-mcp` 目录执行 `npm pack`，然后安装生成的 `.tgz`；或直接运行下面的本地安装方式。

## 在本地仓库安装（源码用户）

在 sshlab-mcp 仓库中先完成 Python 环境安装和项目登记，然后运行：

```bash
.venv/Scripts/python.exe -IB -X utf8 scripts/register_dsh.py --profile web --install
```

脚本会根据当前仓库的 `.venv` 和 `src/launch.py` 生成路径已解析的连接包到 `.runtime/dsh-sshlab-mcp/`，再调用官方的 `dsh plugin --profile <profile> add <目录>`。移动仓库或重建虚拟环境后重新运行即可。

## 手动配置（环境变量模板）

仓库里的 `cordis.patch.yml` 从环境变量读取路径，适合通过 npm、tarball 或 git 安装：

```bash
export SSHLAB_MCP_PYTHON="<仓库>/.venv/Scripts/python.exe"
export SSHLAB_MCP_ENTRY="<仓库>/src/launch.py"
dsh plugin --profile web add ./dsh/sshlab-mcp
```

## 行为说明

- 工具名统一为 `mcp__sshlab_mcp__*`。44 个工具默认 `toolLoading: on-demand`，模型用 `mcp__sshlab_mcp__load_tools` 按需加载；需要全部常驻时把该行改为 `eager` 或删除。
- `toolCallTimeoutMs: 180000` 对应现有 Codex 注册中的 180 秒工具超时；SSH 传输较慢时可按需调大。
- 凭据保存在 Windows 凭据管理器中，调用日志默认写在 sshlab-mcp 安装目录的 `logs/call-log.jsonl`，不会写入仓库。
- 关闭或移除 bundle 会移除这些工具，不影响 sshlab-mcp 的项目配置和后台任务记录。

## 许可证

本项目采用 Apache License 2.0，版权署名见 `NOTICE`，完整条款见 `LICENSE`。
