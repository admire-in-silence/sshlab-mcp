# sshlab-mcp DSH plugin

> **风险提示**：本插件提供的工具会通过 SSH 对远端服务器执行文件同步、传输、任务启动和停止等写操作。请在生产环境中谨慎使用，先核对目标项目、服务器、路径、权限和将要执行的命令，并对重要数据做好备份。因工具错误、配置不当、误操作或其他使用本插件造成的一切损失，作者概不负责，由使用者自行承担。

这是一个 DeepSeek Harness 组合包（bundle），包含两部分：

- `@deepseek-ai/dsh-mcp-client` 连接本机 sshlab-mcp 的 stdio 服务，提供 `mcp__sshlab_mcp__*` 工具。
- 一个纯本地 Host 插件与 Web 配置页面（侧边栏 **SSH 实验环境**），用表格查看、添加、编辑服务器和项目，测试连接、设置密码、切换默认服务器。添加服务器时可从 `~/.ssh/config` 的 Host 列表导入主机、端口和用户名；添加项目时可通过 DSH 原生的 Windows 文件夹对话框选择本机目录。页面接口使用 DSH 自带的登录认证，仅绑定本机。

## 只推荐：在 DSH 的 PTC 模式下使用

在 DeepSeek Harness 中**只推荐在 PTC（`run_code`）模式下使用 sshlab-mcp 工具**，不建议在标准模式下直接调用：先通过 `mcp__sshlab_mcp__load_tools` 按需加载，再在一次 `run_code` 执行中组合调用所需工具，避免把 48 个工具全部展开到主对话。bundle 的会话事件监听只响应 PTC 的 `tool/ptc-dispatch-start` 和 `tool/ptc-dispatch` 事件；DSH 标准模式直接调用 sshlab-mcp 工具时不会触发自动打开的 MCP 日志终端。

需要查看概况时，可一次调用 `server_overview(sections=["jobs","transfers","monitor"])`。这会读取本机统计，不连接 SSH。

npm 包内置 sshlab-mcp 的 Python 服务源码和锁定版本的依赖清单，但不包含已经安装的 Python 依赖或虚拟环境，也不包含 `postinstall` 脚本。

## 从 npm 安装

```bash
dsh plugin --profile web add sshlab-mcp-dsh
```

源码仓库内提供了 `scripts/install_dsh.py`：它会并行探测官方 npm 源与国内 `npmmirror` 源的响应和下载速率，自动选择最快的可用源执行上述安装，并在失败时重试其他可用源（可用 `SSHLAB_MCP_NPM_REGISTRY` 强制指定源）。不运行脚本时，国内网络也可以手动指定镜像：

```bash
dsh plugin --profile web add sshlab-mcp-dsh --registry https://registry.npmmirror.com/
```

安装完成后，插件首次加载（打开 DSH Web 或首次连接 MCP）会自动执行环境初始化，不需要提前安装 sshlab-mcp 源码，也不需要运行 `register_dsh.py`：

1. 查找可用的 Python 3.11+ 解释器：优先使用 `SSHLAB_MCP_SYSTEM_PYTHON`。仅在 DSH Desktop 运行时（`DSH_PROFILE=desktop` 或 Electron 进程）或显式设置了 `DSH_PRIMARY_RUNTIME` 时，才尝试 DSH 自带的 primary runtime Python（默认位于 `%USERPROFILE%\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe`，需平台和架构匹配并支持 `venv`）；其余情况跳过该目录，依次尝试系统 `py -3.11`、`python`、`python3`。不会向 DSH 自带的 Python 环境安装依赖。
2. 在 `%USERPROFILE%\.sshlab-mcp\runtime\<版本>\` 创建虚拟环境 `venv`。
3. 并行探测官方 PyPI 与国内镜像（清华、阿里云）的响应和下载速率，自动用最快的可用源执行 `pip install -r requirements-lock.txt` 安装 Python 依赖（首次初始化需要联网）；可用 `SSHLAB_MCP_PIP_INDEX_URL` 强制指定源，或由 `PIP_INDEX_URL` 保持已有配置。
4. 在隔离的配置目录中检查运行依赖并验证 48 个 MCP 工具可以注册，检查成功后写入 `runtime.json`。
5. 把该运行时的 `python` 和 `runtime\src\launch.py` 写入 `%USERPROFILE%\.sshlab-mcp\dsh.json`。

首次初始化通常需要几十秒到几分钟。侧边栏 **SSH 实验环境** 显示查找 Python、创建环境、安装依赖和自检的进度。等待其他进程和初始化共用 15 分钟，DSH 的启动超时为 16 分钟。多个进程同时首次启动时共用安装结果。安装进程意外退出后，下次启动会回收已确认失效的锁。初始化完成后启动会复用已有环境。

配置目录 `C:\Users\<用户>\.codex\sshlab-mcp` 由 sshlab-mcp 在第一次保存服务器或项目时自动创建，页面会显示实际路径。

DSH 的 pnpm 默认会阻止依赖包的安装脚本，因此本包不在 `npm install` 阶段用 `postinstall` 静默执行，而是由插件加载时的 Host 端自动执行上述初始化指令；不需要批准安装脚本。若首次初始化失败（例如缺少 Python 3.11 或网络不可用），修正后可在页面点击 **重试**。需要查看具体报错时，在 Git Bash 运行以下命令。

```bash
node "$HOME/.dsh/profiles/web/node_modules/sshlab-mcp-dsh/bootstrap.mjs" --setup
```

如果设置了 `SSHLAB_MCP_PYTHON` 和 `SSHLAB_MCP_ENTRY`，它们会覆盖内置运行时，直接使用指定的外部 sshlab-mcp 安装。桌面版 DSH 如果从图标启动，安装后需要重新加载或重启 DSH。

首次配置顺序：在页面添加服务器（可先从 `~/.ssh/config` 导入，再填写别名、主机、端口、用户名，可同时设置 SSH 密码），添加项目（点击“选择文件夹”打开 Windows 文件夹对话框选择本机目录，再填写远端根目录、远端 Python 和允许的服务器），然后点击“测试连接”。SSH 密码也可以稍后在页面或本机终端通过 `bash sshlab-mcp.sh passwd <别名>` 录入。

已登记的服务器可在表格中点击“编辑”再次修改名称、主机、端口、用户名和权限；修改主机、端口或用户名会使原有凭据失效，需要同时填写新密码，或保存后重新设置密码并测试连接。导入 `.ssh/config` 只读取 Host、HostName、User、Port（含 `Host *` 默认值），不会读取密钥或执行其中的 ProxyCommand。文件夹选择使用 DSH 的 `directoryPicker` 原生能力；如果 DSH 运行在远程浏览器模式并使用网页目录浏览，页面会提示改为手动输入路径。

## MCP 日志终端

DSH Web/Desktop 提供侧边栏终端控制器。**MCP 日志终端默认关闭**；在 **SSH 实验环境** 页面勾选 **MCP 日志终端** 后，本 bundle 只会在 DSH 的 PTC（`run_code`）模式下，于当前会话第一次通过 PTC 调用 `mcp__sshlab_mcp__*` 工具时，自动在侧边栏打开一个标题为 `sshLab MCP logs` 的终端。DSH 标准模式直接调用这些工具时永不自动打开日志终端。，运行 sshlab-mcp 自带的 `calls --follow -n 20` 查看器，实时显示工具名、参数、结果、错误和耗时。只会响应 sshlab-mcp 的 MCP 工具调用，不会因为其他 DSH 工具而触发；每个会话最多自动打开一次，子会话会被跳过。一旦为该会话打开过终端（包括用户在终端启动期间手动关闭），后续调用不会再次自动打开；已处理会话的记录保存在 `%USERPROFILE%\.sshlab-mcp\log-terminal-sessions.json`，DSH 重启或插件重新加载后仍然生效。该实现直接使用官方侧边栏终端控制器，不依赖 `@deepseek-ai/dsh-experimental-terminal-bundle` 的 Agent 终端工具；启用该 terminal bundle 后也可以和其中的 `terminal_*` 工具同时使用。

如果运行环境没有可用的终端控制器，则会静默跳过，不影响页面和 MCP 工具。默认关闭时可以在 **SSH 实验环境** 页面顶部的 **MCP 日志终端** 复选框开启；页面通过 DSH 的 `configEditor` 把 `mcpLogTerminal` 保存到 profile patch，切换后 Host 插件会重新加载使设置生效。也可以在 bundle 的 Host 行里开启（默认 `false`）：

```yaml
- id: sshlab-mcp-dsh
  name: sshlab-mcp-dsh
  config:
    mcpLogTerminal: true
```

如果是在 profile 中覆盖已安装 bundle 的配置，使用不带 `insert` 的补丁（`config` 会整体替换，因此要写全）。例如强制关闭：

```yaml
- id: sshlab-mcp-dsh
  config:
    mcpLogTerminal: false
```

Windows 上日志终端使用 `cmd` 作为 shell，避免受限 PowerShell 尝试写入用户目录下的 PSReadLine 历史文件时出现访问被拒绝提示。日志终端读取的是 sshlab-mcp 的 `logs/call-log.jsonl`（npm 运行时下位于 `~\.sshlab-mcp\runtime\<版本>\logs\call-log.jsonl`），可能包含参数和结果摘要，请按本机敏感日志保管。

## 在本地仓库安装（源码用户）

在 sshlab-mcp 仓库中完成 Python 环境安装后运行：

```bash
.venv/Scripts/python.exe -IB -X utf8 scripts/register_dsh.py --profile web --install
```

脚本会生成写有绝对路径的本地连接包到 `.runtime/dsh-sshlab-mcp/`，同时更新 `~/.sshlab-mcp/dsh.json`，再调用官方 `dsh plugin --profile <profile> add <目录>`。移动仓库或重建虚拟环境后重新运行即可。

国内网络下载源码可改用 Gitee 镜像：`https://gitee.com/admirein/sshlab-mcp`。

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
- 凭据保存在 Windows 凭据管理器中。npm 内置运行时模式下，调用日志默认写在 `%USERPROFILE%\.sshlab-mcp\runtime\<版本>\logs\call-log.jsonl`；源码模式下写在 sshlab-mcp 安装目录的 `logs/call-log.jsonl`，都不会写入仓库。
- 关闭或移除 bundle 会移除工具和页面，但不删除 `%USERPROFILE%\.sshlab-mcp\runtime\` 下的运行时和 sshlab-mcp 的项目配置、后台任务记录，可按需手动清理。

## 发布（Trusted Publishing）

仓库使用 npm Trusted Publishing（OIDC）发布 `sshlab-mcp-dsh`，不需要 `NPM_TOKEN` 或本地 OTP。首次需要 npm 包信任配置：

```bash
npm trust github sshlab-mcp-dsh --file publish-npm.yml --repository admire-in-silence/sshlab-mcp --allow-publish --yes
```

发布新版本：

```bash
git tag dsh-v<版本号>
git push origin dsh-v<版本号>
```

`.github/workflows/publish-npm.yml` 先复用 Windows 持续集成检查，验证依赖、工具注册、测试和打包内容。检查通过且 tag 版本与 `package.json` 一致时运行 `npm publish --access public`；也可以在 GitHub Actions 页面手动触发 `workflow_dispatch`。只有发布任务请求 `id-token: write` 权限。

## 许可证

本项目采用 Apache License 2.0，版权署名见 `NOTICE`，完整条款见 `LICENSE`。
