# sshlab-mcp DSH connection bundle

这是一个纯配置的 DeepSeek Harness 组合包（bundle）：`cordis.patch.yml` 插入 DSH 自带的 `@deepseek-ai/dsh-mcp-client`，通过 stdio 连接本机的 sshlab-mcp 服务。它不包含 Python 服务本身，也不会在安装时执行构建脚本。

## 推荐安装方式

在 sshlab-mcp 仓库中先完成 Python 环境安装和项目登记，然后运行：

```bash
.venv/Scripts/python.exe -IB -X utf8 scripts/register_dsh.py --profile web --install
```

脚本会根据当前仓库的 `.venv` 和 `src/launch.py` 生成路径已解析的连接包到 `.runtime/dsh-sshlab-mcp/`，再调用官方的 `dsh plugin --profile <profile> add <目录>`。移动仓库或重建虚拟环境后重新运行即可。

## 手动安装（npm/git 分发模板）

仓库里的这份模板从环境变量读取路径，适合发布到 npm 或通过 git 安装：

```bash
export SSHLAB_MCP_PYTHON="<仓库>/.venv/Scripts/python.exe"
export SSHLAB_MCP_ENTRY="<仓库>/src/launch.py"
dsh plugin --profile web add ./dsh/sshlab-mcp
```

当前 `package.json` 带 `private: true`，正式发布前按需移除并核对 `files` 打包清单。桌面版 DSH 如果不继承终端环境变量，推荐使用上面的推荐安装方式（生成绝对路径的本地连接包）。

## 行为说明

- 工具名统一为 `mcp__sshlab_mcp__*`。44 个工具默认 `toolLoading: on-demand`，模型用 `mcp__sshlab_mcp__load_tools` 按需加载；需要全部常驻时把该行改为 `eager` 或删除。
- `toolCallTimeoutMs: 180000` 对应现有 Codex 注册中的 180 秒工具超时；SSH 传输较慢时可按需调大。
- 凭据保存在 Windows 凭据管理器中，调用日志默认写在 sshlab-mcp 安装目录的 `logs/call-log.jsonl`，不会写入仓库。
- 关闭或移除 bundle 会移除这些工具，不影响 sshlab-mcp 的项目配置和后台任务记录。
