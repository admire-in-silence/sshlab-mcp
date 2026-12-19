# sshlab-mcp

[GitHub 仓库](https://github.com/admire-in-silence/sshlab-mcp) · [Gitee 镜像](https://gitee.com/admirein/sshlab-mcp) · [配置流程](docs/CONFIGURATION.md) · [使用与配置](docs/GUIDE.md) · [48 个接口](docs/API.md) · [项目示例](examples/projects.example.toml) · [服务器示例](examples/servers.example.toml) · [升级与回滚](docs/UPGRADE.md) · [验收记录](docs/TEST_REPORT.md)

sshlab-mcp 是一个通过 SSH 管理 Linux 服务器上代码、数据与训练任务的 MCP 服务。MCP、配置解析、SQLite、队列调度和通知均在本机运行；远端只使用已有的 Python 和 SSH 访问，无需安装常驻服务。

同一 Windows 用户下的 MCP 项目共用一套 `sshlab_mcp` 程序。服务会根据启动目录匹配已登记的项目。未匹配时可查看本机配置、登记服务器或新项目，也可显式传 `project_id` 选择已有项目。

> **风险提示**：本工具会通过 SSH 对远端服务器执行文件同步、传输、任务启动和停止等写操作。请在生产环境中谨慎使用，先核对目标项目、服务器、路径、权限和将要执行的命令，并对重要数据做好备份。因工具错误、配置不当、误操作或其他使用本工具造成的一切损失，作者概不负责，由使用者自行承担。

> **DeepSeek Harness（DSH）使用模式**：在 DSH 中**只推荐使用 PTC（`run_code`）模式**调用 sshlab-mcp 工具；不建议在 DSH 标准模式下直接调用。

## 安装

首次使用请先看[配置流程](docs/CONFIGURATION.md)。DSH 用户可以[直接安装插件](dsh/sshlab-mcp/README.md)。使用源码时，在 Windows 的 Git Bash 中克隆仓库并准备独立的 Python 3.11 环境。

```bash
git clone https://github.com/admire-in-silence/sshlab-mcp.git sshlab-mcp
cd sshlab-mcp
uv venv --python 3.11 .venv
uv pip install --python .venv/Scripts/python.exe -r requirements/requirements-lock.txt
.venv/Scripts/python.exe -IB -X utf8 scripts/verify.py --direct
```

国内网络如果访问 GitHub 较慢，可改用 Gitee 镜像克隆同一仓库（以下步骤任选其一克隆即可）：

```bash
git clone https://gitee.com/admirein/sshlab-mcp.git sshlab-mcp
```

使用 Codex 时，在安装目录继续运行以下命令。使用 Antigravity 或其他客户端时，改按 [MCP 客户端接入](docs/MCP_CLIENTS.md)配置同一个入口。

```bash
.venv/Scripts/python.exe -IB -X utf8 scripts/register.py --install
```

接入客户端后，按[首次配置流程](docs/CONFIGURATION.md)先登记服务器，再绑定业务项目并验证连接。已经能连接的项目可以直接[配置项目规则和技能](docs/CONFIGURATION.md#配置项目规则和技能)，让 Agent 在新会话里核对目标、权限和操作步骤。

运行和开发分别使用两份锁定清单。需要运行测试时，用 `uv pip install --python .venv/Scripts/python.exe -r requirements/requirements-dev-lock.txt` 安装开发环境。完整检查见[升级与回滚](docs/UPGRADE.md)。

## 立即使用

完成登记后，在安装目录的 Git Bash 窗口运行。前两条查看本机登记，后两条选择已登记项目。

```bash
ssh_mcp="$PWD/sshlab-mcp.sh"
bash "$ssh_mcp" projects
bash "$ssh_mcp" servers
bash "$ssh_mcp" --project demo --once
bash "$ssh_mcp" --project demo --all --once
```

也可以直接让 MCP 客户端调用 `project_list` 和 `server_list`，核对项目、服务器和权限后执行任务。要一起查看训练、传输和监控的本机统计，可调用 `server_overview(sections=["jobs","transfers","monitor"])`。需要实时状态时再按任务查询。

## 在 DeepSeek Harness（DSH）中使用

[dsh/sshlab-mcp](dsh/sshlab-mcp/README.md) 是 DSH 插件包（bundle）：通过 DSH 自带的 `@deepseek-ai/dsh-mcp-client` 以 stdio 连接 sshlab-mcp，并在 DSH 侧边栏增加 **SSH 实验环境** 页面，用表格配置服务器和项目。可以直接从 npm 安装（推荐，内置 Python 服务源码）：

```bash
dsh plugin --profile web add sshlab-mcp-dsh
```

在源码仓库内也可以运行安装脚本：它会并行探测官方 npm 源与国内 `npmmirror` 源的响应和下载速率，自动选择最快的可用源执行 `dsh plugin --profile web add sshlab-mcp-dsh`，失败时自动尝试其他可用源，并支持用 `SSHLAB_MCP_NPM_REGISTRY` 强制指定源：

```bash
.venv/Scripts/python.exe -IB -X utf8 scripts/install_dsh.py --profile web
```

不使用脚本时，国内网络也可以手动指定 npm 镜像：

```bash
dsh plugin --profile web add sshlab-mcp-dsh --registry https://registry.npmmirror.com/
```

npm 包不包含已安装的 Python 依赖；首次加载插件时 Host 端会自动查找可用的 Python 3.11+（仅在 DSH Desktop 或显式设置 `DSH_PRIMARY_RUNTIME` 时优先使用 DSH 自带的 primary runtime Python，否则使用本机 Python）、在 `%USERPROFILE%\.sshlab-mcp\runtime\<版本>\` 创建虚拟环境并安装依赖，然后写入 `%USERPROFILE%\.sshlab-mcp\dsh.json`。首次初始化需要联网；安装依赖前会并行探测官方 PyPI 与国内镜像（清华、阿里云）的响应和下载速率，自动选择最快的可用源，可用 `SSHLAB_MCP_PIP_INDEX_URL` 指定源，或由 `PIP_INDEX_URL` 保持已有配置。在 **SSH 实验环境** 页面可查看安装进度，失败后可以重试。服务完成依赖检查和工具注册验证后才会启用新运行环境。也可以用源码方式生成连接包并安装到指定 profile：

```bash
.venv/Scripts/python.exe -IB -X utf8 scripts/register_dsh.py --profile web --install
```

脚本会把当前仓库的 Python 解释器和 `src/launch.py` 绝对路径写入 `.runtime/dsh-sshlab-mcp/` 以及 `~/.sshlab-mcp/dsh.json`，再调用 `dsh plugin --profile <profile> add <目录>`。省略 `--install` 时只生成并打印命令，也可以在 DSH 的 **Plugins → Add plugin** 中选择生成的目录。

源码方式生成的本地连接包会直接指向当前仓库的 Python 和 `src/launch.py`，适合开发和调试；移动仓库或重建 `.venv` 后重新运行脚本。`SSHLAB_MCP_PYTHON` / `SSHLAB_MCP_ENTRY` 环境变量仍然可以覆盖任何自动解析结果。

连接包默认按需加载 48 个工具（`toolLoading: on-demand`），模型通过 `mcp__sshlab_mcp__load_tools` 取用；在 DSH 中同样先用 `project_list`、`server_list`，跨项目时显式传 `project_id`。打开侧边栏 **SSH 实验环境** 可添加或编辑服务器、登记项目、从 `~/.ssh/config` 导入主机、用 Windows 文件夹对话框选择项目目录、录入 SSH 密码、测试连接和切换默认服务器；其他 agent 也可通过 MCP 的 `config_status`、`client_config`、`server_add`、`project_add` 查看和登记配置（SSH 密码不经过 MCP）。在 DeepSeek Harness 中**只推荐在 PTC（`run_code`）模式下使用 sshlab-mcp 工具**：按需加载工具并在一次 PTC 执行中组合调用，避免把 48 个工具全部展开到主对话；请勿在标准模式下直接调用这些工具。**MCP 日志终端默认关闭**；可在 **SSH 实验环境** 页面勾选 **MCP 日志终端** 开启，或在 bundle 配置中设置 `mcpLogTerminal: true`。开启后，仅在 DSH 的 PTC（`run_code`）模式下，当前会话第一次调用 `mcp__sshlab_mcp__*` 会在侧边栏打开 `sshLab MCP logs` 终端，实时显示 sshlab-mcp 的 MCP 调用日志；DSH 标准模式下永不自动打开。每个会话只自动打开一次，手动关闭终端后不会再次自动打开。

其他 MCP 客户端（Codex、Antigravity、Claude Code 等）共用同一个 stdio 入口，通用配置与注意事项见 [MCP 客户端接入](docs/MCP_CLIENTS.md)。

## 让新项目使用同一服务

先按[配置流程](docs/CONFIGURATION.md)登记服务器别名 `lab`。在安装目录运行下面的命令，把本机目录映射到远端项目的 `src/`。请按实际情况替换路径、项目编号、服务器别名及解释器。

```bash
ssh_mcp="$PWD/sshlab-mcp.sh"
bash "$ssh_mcp" project-add demo --local "C:/Work/demo" \
  --server lab --root /srv/demo --python /usr/bin/python3 \
  --local-code . --remote-code src
bash "$ssh_mcp" --project demo projects
```

登记只写本机，默认启用读取和索引。已有项目请按[使用说明](docs/GUIDE.md#修改现有项目和服务器)修改对应条目。

## 目录

| 目录 | 内容 |
|---|---|
| `src/` | [MCP 入口](src/launch.py)、[终端入口](src/cli.py)、[工具实现](src/server.py) 及后台任务 |
| `docs/` | [配置流程](docs/CONFIGURATION.md)、[使用指南](docs/GUIDE.md)、[接口手册](docs/API.md)、[MCP 客户端接入](docs/MCP_CLIENTS.md)、[数据库](docs/DATABASE.md)、[升级与回滚](docs/UPGRADE.md)、[验收记录](docs/TEST_REPORT.md) |
| `examples/` | [项目示例](examples/projects.example.toml)、[服务器示例](examples/servers.example.toml)、[AGENTS.md 模板](examples/AGENTS.example.md)、[SKILL.md 模板](examples/sshlab-mcp/SKILL.md) |
| `scripts/` | [注册](scripts/register.py)、[DSH 注册](scripts/register_dsh.py)、[DSH npm 安装](scripts/install_dsh.py)、[部署验证](scripts/verify.py)、[性能测量](scripts/benchmarks.py) |
| `dsh/` | [DSH 插件包](dsh/sshlab-mcp/README.md)，MCP 连接与 Web 配置页面 |
| `tests/` | 离线回归测试和 [Git Bash 启动测试](tests/test_launcher.sh) |
| `requirements/` | [运行依赖](requirements/requirements.txt)、[开发依赖](requirements/requirements-dev.txt)、[运行锁定清单](requirements/requirements-lock.txt)、[开发锁定清单](requirements/requirements-dev-lock.txt) |
| `.venv/` | 这套程序专用的 Python 环境（本地创建，不纳入版本控制） |

## 本机配置和记录

| 用途 | 位置 |
|---|---|
| MCP 用户级注册 | `~/.codex/config.toml` 中的 `[mcp_servers.sshlab_mcp]` |
| 项目映射与可用权限 | `~/.codex/sshlab-mcp/projects.toml` |
| 服务器别名与连接设置 | `~/.codex/sshlab-mcp/servers.toml` |
| 新项目本机记录 | `~/.codex/sshlab-mcp/state/<项目编号>/servers/<服务器身份>/` |
| DSH 连接包模板 | `dsh/sshlab-mcp/` |
| 本机生成的 DSH 连接包 | `.runtime/dsh-sshlab-mcp/`（不纳入版本控制） |
| DSH 插件路径配置 | `~/.sshlab-mcp/dsh.json`（不写入 `.codex`） |

如已设置 `CODEX_HOME`，它替换上面的 `~/.codex`。全局注册使用安装目录的绝对路径。迁移文件夹之前先看[升级与回滚](docs/UPGRADE.md)。

## 许可证

本项目采用 Apache License 2.0，版权署名为 admire-in-silence，详见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。
