# 升级与回滚

[使用说明](GUIDE.md) · [数据库](DATABASE.md) · [验收记录](TEST_REPORT.md)

本文说明安装、迁移、备份、核验和回滚的通用流程。升级前请先阅读对应版本的提交说明。

## 升级前

1. 记录正在运行的训练、监控和传输，等待或暂停相关任务。
2. 运行 `backup --all` 为每个需要保护的项目生成状态库备份。
3. 备份你的用户配置目录（`~/.codex/sshlab-mcp/`，或 `CODEX_HOME` 下的对应目录）以及安装目录中按需保留的 `logs/`、`.venv/`。
4. 停止会写状态库的 MCP 进程后再替换程序文件。数据库升级前会自动备份，遇到更高版本会拒绝原地降级。

## 安装与迁移

程序由 [入口脚本](../sshlab-mcp.sh)、`src/`、`docs/`、`examples/`、`scripts/`、`tests/` 和 `requirements/` 组成，使用独立的 Python 3.11 环境。虚拟环境不纳入版本控制，应在每台电脑上单独创建。

首次从源码部署到另一台 Windows 电脑时，使用本机 Python 3.11 与 uv 创建新环境：

```bash
cd <安装目录>
uv venv --python 3.11 .venv
uv pip install --python .venv/Scripts/python.exe -r requirements/requirements-lock.txt
uv pip check --python .venv/Scripts/python.exe
.venv/Scripts/python.exe -IB -X utf8 scripts/verify.py --direct
.venv/Scripts/python.exe -IB -X utf8 scripts/register.py --install
.venv/Scripts/python.exe -IB -X utf8 scripts/register.py
```

完全离线安装需事先准备好 Python 和依赖缓存，可在 uv 命令中使用 `--offline`。[运行锁定清单](../requirements/requirements-lock.txt) 仅包含运行服务及其依赖所需的软件包。测试和性能复核使用包含运行依赖的[开发锁定清单](../requirements/requirements-dev-lock.txt)。更新时保留已有的日志和设置。状态库仍为版本 21，第一次访问会补齐索引、触发器，旧的分页游标需要重新查询。

`scripts/register.py` 不带参数只检查。带 `--install` 时备份已有用户配置并追加注册，保留其他工具和设置。相同配置不会重复写入；遇到不同的同名配置会停止并保留原文件。

迁移安装目录时，先备份并确认原注册所指向的程序，再只更新 `[mcp_servers.sshlab_mcp]` 段的解释器和入口绝对路径。连接、凭据、项目映射和状态库位于用户配置与状态目录中，不随安装目录移动。新会话通过 `project_list` 核实工作目录匹配。

## 备份与校验

在 Git Bash 中选定项目后备份。多项目时对每个需要保护的项目分别运行一次。

```bash
ssh_mcp="./sshlab-mcp.sh"
bash "$ssh_mcp" --project demo doctor --all
bash "$ssh_mcp" --project demo backup --all
bash "$ssh_mcp" --project demo --all --once
```

`backup --all` 遍历该项目允许的服务器。使用 SQLite 在线备份接口，包含已提交到 WAL 的事务，校验完整性、外键、服务器身份并记录哈希。没有数据库的服务器标记为 `absent`。成功后会显示备份编号。

| 内容 | 位置 |
|---|---|
| 项目状态及清单 | `~/.codex/sshlab-mcp/state/<项目编号>/rollback/<备份编号>/` |
| 连接和项目配置快照 | `~/.codex/sshlab-mcp/backups/<备份编号>/` 下的 `servers.toml`、`projects.toml` |

手工备份中的项目和服务器配置不含 SSH 密码。用户级配置快照可能包含其他工具的私有设置，所有备份仅限本机妥善保管。备份不包含远端文件、原始数据、传输分块、终端日志或 Windows 凭据。请勿把备份、数据库、日志提交到仓库。设置 `CODEX_HOME` 后，按该目录定位用户配置和状态。

## 核验

进入安装目录，核实当前注册和本机项目。最后一条需要访问实际 SSH，默认不执行传输或训练。

```bash
cd <安装目录>
.venv/Scripts/python.exe -IB -X utf8 scripts/register.py
.venv/Scripts/python.exe -IB -X utf8 scripts/verify.py --project demo --server lab
.venv/Scripts/python.exe -IB -X utf8 scripts/verify.py --cwd "$PWD" --server lab --live
```

在 Windows、Git Bash、Python 3.11 和 Node.js 24 环境中运行完整检查。

```bash
uv pip install --python .venv/Scripts/python.exe -r requirements/requirements-dev-lock.txt
.venv/Scripts/python.exe -B -m ruff check src scripts tests
.venv/Scripts/python.exe -B -m ruff format --check src scripts tests
.venv/Scripts/python.exe -B -m pytest -q --tb=short
bash tests/test_launcher.sh
node --test tests/test_dsh.mjs
bash tests/test_package.sh
```

## 配置变化和恢复

- 变更服务器别名、登录身份、项目本机根、项目编号、远端根或解释器前，请查明未完成的传输和托管训练，保存原绑定。新身份可能显示空记录，旧库仍在原位置。项目名称和密码可独立更新。
- 旧项目的 `v21_state` 和 `compatibility.credential_salt` 分别维护原状态与原登录凭据的寻址。不要套用到新项目。若移动旧项目，应一起保留状态目录并修正用户级项目路径。
- 调整分组后，下一次读取工作区时会更新默认索引范围。受影响的旧游标失效，完整刷新前标记为待核实。自定义工作区与新分组重名时，先换一个分组名，保留原有自定义范围。
- 局部扫描中断后，继续使用同一工作区、路径和 `next_cursor` 调用 `workspace_refresh`。若游标已失效，重新开始该范围。索引重建不应清除实验、训练、传输及未完成分块。
- 启动 MCP 时只尝试恢复当前登记项目的活动队列。显式从另一项目查询本机缓存不会启动它的队列。已暂停的任务不会自动恢复。修改项目设置会让旧后台进程停止接管，确认原绑定后重新打开该项目，或通过原编号恢复。
- 传输中断先查 `transfer_status`，保留临时分块和原文件。提交训练中断先按原编号查 `job_status`，必要时核对服务器上的托管任务。仅凭本机没有记录，无法确定服务器是否仍在训练。

## 回滚顺序

1. 核对当前项目和服务器，记录正在运行的训练、监控及传输。暂停相关传输和本机监控，保留分块与已提交训练。关闭会写入该库的本机进程，再给当前状态单独做一份备份。
2. 仅回退程序时，优先保留最近的有效状态库。按需对照升级前的代码与文档快照恢复程序文件，核实当前用户配置，仅调整对应的 `sshlab_mcp` 段，保留其他工具和后续修改。
3. 必须恢复数据库时，先在独立目录校验 `manifest.json` 中的项目、服务器身份和 SHA-256。以只读方式执行 `PRAGMA integrity_check` 和 `PRAGMA foreign_key_check`。保留现有数据库、WAL 和 SHM 的整套副本，避免把旧快照与新日志混用。
4. 对照快照逐项恢复必要配置，避免回退其他项目。新会话中先检查项目和服务器列表、`doctor`、索引条目与任务编号，再按需只读联网核验。
5. 恢复后重启 MCP 进程，让新代码重新加载。
