# sshlab-mcp DSH plugin

这是一个 DeepSeek Harness 组合包（bundle），包含两部分：

- `@deepseek-ai/dsh-mcp-client` 连接本机 sshlab-mcp 的 stdio 服务，提供 `mcp__sshlab_mcp__*` 工具。
- 一个纯本地 Host 插件与 Web 配置页面（侧边栏 **SSH 实验环境**），用表格查看、添加、编辑服务器和项目，测试连接、设置密码、切换默认服务器。添加服务器时可从 `~/.ssh/config` 的 Host 列表导入主机、端口和用户名；添加项目时可通过 DSH 原生的 Windows 文件夹对话框选择本机目录。页面接口使用 DSH 自带的登录认证，仅绑定本机。

npm 包不包含 Python 服务本身，也不会在安装时执行构建脚本。

## 从 npm 安装

使用前先按主仓库 README 安装 sshlab-mcp 的 Python 3.11 环境（需使用包含 `src/dsh_bridge.py` 的版本），然后在仓库目录执行一次：

```bash
.venv/Scripts/python.exe -IB -X utf8 scripts/register_dsh.py --config-only
```

它会把本机解释器与 `src/launch.py` 的路径写入 `~/.sshlab-mcp/dsh.json`（Windows 为 `%USERPROFILE%\.sshlab-mcp\dsh.json`），不写 `.codex` 目录。然后安装：

```bash
dsh plugin --profile web add sshlab-mcp-dsh
```

安装后不需要手动设置环境变量。打开 DSH Web 后，侧边栏会出现 **SSH 实验环境** 页面，可在其中添加服务器和项目。如果环境中已经存在 `SSHLAB_MCP_PYTHON` 或 `SSHLAB_MCP_ENTRY`，它们仍然优先于 `dsh.json`。桌面版 DSH 如果从图标启动，需要重启 DSH 使其重新加载插件和配置；移动仓库或重建 `.venv` 后重新执行 `--config-only`。安装后可用 `mcp__sshlab_mcp__load_tools` 加载并调用 `project_list` 验证。

首次配置顺序：在页面添加服务器（可先从 `~/.ssh/config` 导入，再填写别名、主机、端口、用户名，可同时设置 SSH 密码），添加项目（点击“选择文件夹”打开 Windows 文件夹对话框选择本机目录，再填写远端根目录、远端 Python 和允许的服务器），然后点击“测试连接”。SSH 密码也可以稍后在页面或本机终端通过 `bash sshlab-mcp.sh passwd <别名>` 录入。

已登记的服务器可在表格中点击“编辑”再次修改名称、主机、端口、用户名和权限；修改主机、端口或用户名会使原有凭据失效，需要同时填写新密码，或保存后重新设置密码并测试连接。导入 `.ssh/config` 只读取 Host、HostName、User、Port（含 `Host *` 默认值），不会读取密钥或执行其中的 ProxyCommand。文件夹选择使用 DSH 的 `directoryPicker` 原生能力；如果 DSH 运行在远程浏览器模式并使用网页目录浏览，页面会提示改为手动输入路径。

## 在本地仓库安装（源码用户）

在 sshlab-mcp 仓库中完成 Python 环境安装后运行：

```bash
.venv/Scripts/python.exe -IB -X utf8 scripts/register_dsh.py --profile web --install
```

脚本会生成写有绝对路径的本地连接包到 `.runtime/dsh-sshlab-mcp/`，同时更新 `~/.sshlab-mcp/dsh.json`，再调用官方 `dsh plugin --profile <profile> add <目录>`。移动仓库或重建虚拟环境后重新运行即可。

## MCP 配置工具

除业务工具外，连接后 agent 可以直接调用以下本机配置工具，无需先选择项目或服务器：

- `config_status`：查看配置路径、已登记服务器（不含主机/用户名/密码）、项目摘要和 DSH 路径配置状态。
- `client_config`：获取当前 stdio 命令和可粘贴到其他 MCP 客户端的 JSON/TOML 配置片段。
- `project_add`：登记项目（项目编号、本机目录、远端根目录、远端 Python、服务器等）。
- `server_add`：登记服务器的非敏感字段；MCP 不接收密码，返回会提示用户运行 `sshlab-mcp.sh passwd <别名>`。

SSH 密码不会通过 MCP 对话传递。页面中输入的密码只发送到本机 DSH Host 的认证接口，并立即写入 Windows 凭据管理器，不会返回、写入 TOML 或调用日志。

## 行为说明

- 工具名统一为 `mcp__sshlab_mcp__*`。48 个工具默认 `toolLoading: on-demand`，模型用 `mcp__sshlab_mcp__load_tools` 按需加载；需要全部常驻时把该行改为 `eager` 或删除。
- `toolCallTimeoutMs: 180000` 对应现有 Codex 注册中的 180 秒工具超时；SSH 传输较慢时可按需调大。
- 凭据保存在 Windows 凭据管理器中，调用日志默认写在 sshlab-mcp 安装目录的 `logs/call-log.jsonl`，不会写入仓库。
- 关闭或移除 bundle 会移除工具和页面，不影响 sshlab-mcp 的项目配置和后台任务记录。

## 许可证

本项目采用 Apache License 2.0，版权署名见 `NOTICE`，完整条款见 `LICENSE`。
