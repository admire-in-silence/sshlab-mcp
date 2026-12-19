# sshlab-mcp 使用说明

[快速入口](../README.md) · [配置流程](CONFIGURATION.md) · [项目配置](../examples/projects.example.toml) · [服务器配置](../examples/servers.example.toml) · [接口手册](API.md) · [状态库](DATABASE.md) · [升级与回滚](UPGRADE.md) · [测试报告](TEST_REPORT.md)

同一 Windows 用户下的 Codex 项目共用一套 `sshlab_mcp` 程序。Codex、MCP、配置解析、SQLite、队列调度和通知都在本机。服务通过 SSH 使用 Linux 服务器已有的 Python，按需在内存中运行文件操作和训练管理代码。服务器无须访问 OpenAI，也无须安装 Codex、MCP、数据库或常驻服务。

首次使用请按[配置流程](CONFIGURATION.md)接入客户端、登记服务器和项目，再验证连接。已经能连接的项目可直接[配置项目规则和技能](CONFIGURATION.md#配置项目规则和技能)。

## 从一个新会话开始

1. 在 Codex 打开本机项目或其子目录。让 Codex 依次调用 `project_list` 和 `server_list`，核对项目、服务器和有效权限。
2. 在后续调用中保持同一组 `project_id` 与 `server_id`。只看本机时用 `workspace_status(source="cache")`。需要查看真实资源、写入或启动训练前，先用 `workspace_status(source="live")` 核实路径、解释器、GPU 和空间。
3. 工作区先看 `workspace_list`。通过 `workspace_tree`、`search_symbols`、`search_config` 定位，再按需调用 `read_symbol` 或分页的 `read_file`。变更摘要出现后用 `workspace_changes` 查明细。
4. 服务提供 48 个工具。按需加载的客户端可能只展示其中一部分。看不到 `project_list` 时先搜索或按需加载，仍找不到再重新打开项目或重启客户端。

可直接向 Codex 提这类要求。

- “只用本机缓存列出当前项目的服务器、工作区、训练和传输，标出最后核实时间。”
- “用 demo 项目的 lab 服务器刷新 src/configs，仅列出被修改的学习率和数据划分。”
- “对 vision 的 lab 服务器预览 backend 组的 train.py，给我看差异，暂时不要写入。”

## 项目如何匹配

服务以启动时的工作目录为准，选择包含该目录的最深登记目录。显式传入 `project_id` 可以从任意目录选择已登记项目，仅当前调用生效。项目未匹配时可查看本机配置、登记服务器或新项目。已有项目的业务操作需要指定项目。程序只信任本机用户配置，不从仓库读取项目登记或加载仓库的 `.env`。

直接启动和 DSH 代理启动都会保留客户端传入的目录。`project_add(local_root=".")` 与 Git Bash 的 `project-add --local .` 都按各自启动时的工作目录登记。客户端工作目录与实际项目不一致时请使用绝对路径。DSH 网页登记需选择文件夹或手动输入绝对路径。

每个项目有独立的本机根、远端根、解释器、相对路径映射及权限。一个项目可连接多台服务器，同一台服务器可服务多个项目。复用相同登录身份时，共用 Windows 登录凭据。任务、传输、实验、文件索引、扫描进度、终端记录和操作日志分别存储。

**目录映射决定真实文件能否互相影响。** 两个项目若指向同一远端路径，看到的源码、数据和指定输出文件仍可能相同。需要独立工作副本时，为每个项目设置不同的远端根和本机目录。请勿将整个服务器根、磁盘根、系统目录或凭据目录登记为项目。

## 在 Git Bash 添加项目

以下命令均在本机运行。在安装目录中先定义当前窗口使用的脚本变量。

```bash
ssh_mcp="$PWD/sshlab-mcp.sh"
bash "$ssh_mcp" projects
# 若尚未登记服务器，先运行 bash "$ssh_mcp" add lab
bash "$ssh_mcp" servers
bash "$ssh_mcp" project-add --help
```

进入新项目目录，使用已登记的服务器别名和真实的 Linux 路径。下面的示例将本机当前目录映射到远端 `/srv/demo/src`。

```bash
bash "$ssh_mcp" project-add demo \
  --server lab --root /srv/demo --python /usr/bin/python3 \
  --local-code . --remote-code src --datasets datasets
bash "$ssh_mcp" --project demo projects
bash "$ssh_mcp" --project demo doctor --server lab
```

登记会检查本机路径、可用别名和重复项，只写入用户的 `projects.toml`。不会创建远端目录、连接 SSH 或改变默认服务器。首次联网前先核对主机指纹并登记到 `~/.ssh/known_hosts`，再用下列命令检查。

```bash
bash "$ssh_mcp" --project demo test lab
bash "$ssh_mcp" --project demo doctor --server lab --live
```

| 登记参数 | 作用 |
|---|---|
| `demo` | 项目编号，小写字母开头，允许数字、下划线及横线，最长 32 位 |
| `--local C:/Work/demo` | 可选，默认当前目录。用正斜杠，含空格时加引号 |
| `--name "图像实验"` | 可选的显示名 |
| `--server lab` | 可重复，限制可用服务器 |
| `--root /srv/demo` | 已存在的远端项目绝对路径 |
| `--python /usr/bin/python3` | 已存在的远端 Python 解释器。训练也使用它 |
| `--group src` | 主代码分组，默认为 `src` |
| `--local-code . --remote-code .` | 允许把两个项目根直接对应起来。默认远端为 `src` |
| `--datasets datasets` | 可选的数据集根，默认只索引一级 |
| `--allow SYNC --allow UPLOAD` | 按需增加能力，可重复传入 |

## 修改现有项目和服务器

| 文件 | 管理内容 |
|---|---|
| `~/.codex/config.toml` | 用户级 MCP 注册，入口是安装目录内的 [launch.py](../src/launch.py) |
| `~/.codex/sshlab-mcp/servers.toml` | 服务器显示名、连接身份、权限、用户级默认别名 |
| `~/.codex/sshlab-mcp/projects.toml` | 项目映射、可用服务器、权限、各服务器的例外设置 |
| `~/.ssh/known_hosts` | 经可信方式核实的 SSH 主机密钥 |
| Windows 凭据管理器 | 当前用户下的普通凭据，名称前缀为 `SSHLabMCP/` |

设置了 `CODEX_HOME` 时，使用其下的用户配置与 `sshlab-mcp/`。修改前先做本机备份，保留已有条目。不要把示例文件整体覆盖到现有文件上。通过 Git Bash 隐藏提示或 DSH 本机配置页面录入密码，请勿放入 TOML、聊天、命令参数、日志或项目仓库。

- 新增服务器时，运行 `bash "$ssh_mcp" add lab` 登记别名和密码。若已有项目限制了可用服务器，将 `lab` 加入该项目的 `servers` 数组。可通过 `targets.<别名>` 为该服务器指定远端根、解释器或更小的权限。
- 更新已有别名保存的本机密码时，运行 `bash "$ssh_mcp" passwd lab`。该命令不会修改服务器端密码。

确认主机指纹已核对并登记到 `known_hosts` 后，再检查项目允许的服务器并测试连接。遇到主机密钥变化时暂停操作，人工确认。

```bash
bash "$ssh_mcp" --project demo servers
bash "$ssh_mcp" --project demo test lab
```

DSH 插件可直接用 `dsh plugin --profile web add sshlab-mcp-dsh` 安装；npm 包内置 Python 服务源码，首次加载时会自动创建 `%USERPROFILE%\.sshlab-mcp\runtime\<版本>\venv`、安装依赖并写入路径配置（需要本机 Python 3.11+ 和首次联网）。安装后也可以在 DSH 侧边栏的 **SSH 实验环境** 页面查看和添加项目、添加或编辑服务器、录入 SSH 密码、测试连接和切换默认服务器。添加服务器时可从 `~/.ssh/config` 导入主机、端口和用户名；添加项目时可通过 Windows 文件夹对话框选择本机目录。页面接口需要 DSH 登录认证，密码只发送到本机 Host 并写入 Windows 凭据管理器。推荐在 DSH 的 PTC（`run_code`）模式下使用 sshlab-mcp 工具。**MCP 日志终端默认关闭**；可在 **SSH 实验环境** 页面勾选 **MCP 日志终端** 开启，或在 bundle 配置中设置 `mcpLogTerminal: true`。开启后，仅在 DSH 的 PTC（`run_code`）模式下，当前会话第一次调用 `mcp__sshlab_mcp__*` 时 DSH 会打开侧边栏 `sshLab MCP logs` 终端，实时显示 sshlab-mcp 的 MCP 调用日志；DSH 标准模式下永不自动打开。每个会话只自动打开一次，手动关闭终端后不会再次自动打开。

其他客户端接入 MCP 后可用 `config_status` 和 `client_config` 查看配置。用 `server_add` 新增别名后在本机录入密码，用 `project_add` 绑定项目，再调用 `server_test` 验证。

仅在明确需要更改用户默认服务器时运行 `bash "$ssh_mcp" --project demo use lab`。连接校验通过后才会改动用户级默认值。若默认服务器不属于某个项目，该项目仅有一个可用别名时自动选用它，有多个时需明确指定。两种情况都保留用户默认值。已有任务继续绑定原目标。

### 多分组与权限

完整写法见 [projects.example.toml](../examples/projects.example.toml)。每个分组的两个字符串依次是相对于本机项目根和远端项目根的路径。例如 `backend = ["app", "src"]` 将 `app/train.py` 对应到 `src/train.py`。同步传 `group="backend"` 与组内的 `paths=["train.py"]`，检索、读取及训练使用远端项目相对路径 `src/train.py`。

项目省略 `permissions` 时只启用 `READ` 和 `INDEX`。实际能力取服务器、项目和对应服务器例外设置的交集。未填写 `servers` 或显式填空数组时允许用户登记的全部服务器，建议明确列出目标别名。例外配置只能缩小项目权限。

| 能力 | 用途 |
|---|---|
| `READ` | 读取源码、配置、日志和训练状态 |
| `INDEX` | 管理本机工作区和索引。单独启用时只采集元数据 |
| `SYNC` | 代码预览、差异与定向同步，同时需要 `READ` |
| `UPLOAD` | 上传允许的归档或模型文件 |
| `DOWNLOAD` | 下载大文件。取回小型结果还需 `READ` |
| `EXECUTE` | 按明确请求启动或停止托管 Python 训练，启动还需 `READ` |

只读项目仍可更新本机索引、记录、实验草稿和监控设置。权限适用于工具调用。获准运行的训练脚本按远端登录账号的实际权限执行，运行前仍需审查脚本和参数。

### 文件范围和索引

- 默认递归索引代码分组中的代码、脚本与配置。数据集按 `datasets` 只看顶层。托管的 `runs`、`experiments`、`evaluations` 和 `uploads` 仅跟踪已登记文件。其他范围通过 `workspace_configure` 限定文件、目录、过滤条件或深度。
- `search_python_only` 用于源码中的受保护子目录，仅允许检索其直接包含的 Python 文件。不能借此同步或执行它们。代码扩展名及受保护目录见 [projects.py](../src/projects.py)。
- `source="cache"` 只读本机，`auto` 复用 60 秒内的完整索引，过期后按需刷新。没有定时文件扫描。扫描未完成时用返回的扫描游标续扫。下次调用相应项目与服务器时可收到一次 `file_changes` 简报。
- 修改分组路径后自动更新默认工作区，仅失效相关索引及扫描进度。项目根、项目编号、远端根、解释器或连接身份变化可能对应新的状态目录，改动前请看[升级说明](UPGRADE.md)。

完整刷新仍会复核每个扫描条目。工作区内未变化的文件可以共用一条扫描记录。查看最新发现时间用 `workspace_tree(detail_level="full")`，如需重新校验所选范围内的小文件内容，用 `workspace_refresh(hash_small=true)`。大目录续扫短暂复用名称，断线重连后可凭原扫描游标重新核对目录顺序。

连续查看检索结果时保留原查询条件并传入 `next_cursor`。本机搜索使用有容量上限的进程内缓存。缓存淘汰后会按当前索引重算。若提示快照已变更或游标过期，重新查询第一页。实时文本搜索仍会读取文件核对内容。

### 同步和断点续传

单次代码同步选择 1 至 25 个文件，每个至多 2 MiB。先 `sync_preview`，有差异用 `sync_diff`，再按原项目、服务器、方向、组、路径和预览编号执行 `sync_apply`。覆盖须明确授权。源或目标变更后重新预览。

大文件上传到 `uploads` 指定的远端目录。远端下载范围由 `downloads` 限定。本机读写范围由 `local_files` 和 `results` 限定。可选的 `external_inputs` 只接受完整的本机源文件路径。支持常见压缩包、分卷、模型权重和数据格式，详见 [bulk.py](../src/bulk.py)。

1. `transfer_preview` 核对空间、已有目标、大小和断点，保留 `transfer_id`。
2. `transfer_start` 复用原参数和编号。省略分块大小时，新任务默认使用 4 MiB，已有未完成任务沿用原大小。可以显式选 1、2 或 4 MiB。升级前的预览编号仍可配合原参数启动。每累计 16 块、传输过程中经过约一秒或复制结束时，进度和分块记录一起落库。中断后会重新校验已有分块。MCP 只返回进度与校验信息。
3. 暂停用 `transfer_pause`。中断后先查 `transfer_status`，再用原编号 `transfer_resume`。保留已有分块。配置或权限改变后，先确认原目标仍然匹配。
4. 以 `complete` 和最终 SHA-256 一致为成功依据，可用 `transfer_verify` 再次复核。已有不同目标需要明确授权和新的替换预览。本机替换下载限于项目结果目录。

### 一次查看多类状态

`server_overview(server_id="lab", sections=["jobs","monitor","transfers"])` 一次返回训练、监控和传输的本机统计。`all_servers=true` 可按服务器汇总。省略 `sections` 还会返回工作区、实验和最近异常。该调用不会启动 SSH，适合 PTC 先查概况，再对需要核实的任务调用 `job_status`。

### 训练、监控和通知

仅在明确要求时调用 `job_start`，分开传入 Python 脚本、参数、工作目录、设备和实验信息。优先找回原提交。中断或状态为 `unknown` 时先查原编号。用户明确要求另开同参任务后，才用 `allow_duplicate=true` 和新编号。

`job_list(source="live")` 会检查任务目录和回执状态。Linux 上同一连接在 60 秒内可复用元数据未变的已结束任务记录。运行中和状态不明的任务仍实时读取。需要单独确认退出码时用 `job_status`。

默认本机自适应监控，每 15 至 300 秒检查一次。显式指定 `interval_seconds` 时使用 15 至 86400 秒的固定间隔。结论以真实退出码和 `experiment_artifacts` 为准。任务有记录时可通过 `experiment_details` 与 `experiment_compare` 追溯。不同项目使用独立队列。后台进程在队列清空后退出，完成消息仅写入本机终端记录，无弹窗、无外部消息。

服务启动时只恢复当前匹配项目的队列。配置暂不可用、数据库忙或后台进程启动失败时，会保留失败的队列。后续显式 `source="live"` 的操作或启动、恢复任务等操作可重新触发恢复，间隔从 1 秒逐步增至最多 60 秒。已恢复的队列不重复启动，待投递的完成消息也会检查。只查缓存不会因此发起 SSH。

### 常用终端命令

```bash
bash "$ssh_mcp" --project demo --once
bash "$ssh_mcp" --project demo --all --once
bash "$ssh_mcp" --project demo --server lab --follow
bash "$ssh_mcp" --project demo index --status
bash "$ssh_mcp" --project demo index --workspace src --refresh
bash "$ssh_mcp" --project demo index --changes
bash "$ssh_mcp" --project demo backup --all
```

`--all` 只汇总选中项目允许的服务器。普通交互打开时，无活动任务会显示提示，有任务时等待并显示进度。回车关闭，输入 R 后回车刷新。`--once` 适合脚本调用。`Ctrl+C` 退出查看器，`monitor_stop` 暂停监控，两者均不终止训练。跨项目操作时把 `--project` 放在命令最前面。

## 在本机查看 Agent 的 MCP 调用

更新程序后请重启 MCP 客户端或对应的 `sshlab_mcp` 进程。打开**本地 Git Bash** 终端，在安装目录运行以下命令。

```bash
bash "$PWD/sshlab-mcp.sh" calls --follow
```

已在安装目录设置 `ssh_mcp` 变量时，同一窗口切换到其他目录也可以用 `bash "$ssh_mcp" calls -f`。查看器只读本机日志，覆盖当前用户的所有项目，无需登记目录、打开 SQLite 或连接 SSH。启动时显示最近 10 条，随后每 0.5 秒检查新增内容。文件尚未创建时会等待首条记录。按 `Ctrl+C` 退出查看器，不会中断 MCP、SSH 连接或训练。

```bash
ssh_mcp="$PWD/sshlab-mcp.sh"
bash "$ssh_mcp" calls                                # 最近 10 条
bash "$ssh_mcp" calls -n 30                          # 最近 30 条
bash "$ssh_mcp" calls -f -n 0                        # 只看启动后完成的调用
bash "$ssh_mcp" calls -n 5 --tool workspace_status   # 最近 5 条匹配记录
bash "$ssh_mcp" calls -f --tool job_                 # 持续查看训练工具
bash "$ssh_mcp" calls --from-start                   # 从头读取
bash "$ssh_mcp" calls --json -n 1                    # 最近一条，原始 JSONL
bash "$ssh_mcp" calls --errors --since "2026-12-18 22:00"  # 某时间后的失败调用
bash "$ssh_mcp" calls --tool sync_ --until 2026-12-18 --json
bash "$ssh_mcp" calls --help
```

`--tool` 按工具名子串筛选，再取最近 N 条。默认格式按当地时间显示工具、状态、耗时、项目、服务器、输入和输出或错误。`--json` 的标准输出仅含 JSON 行，路径及等待提示写到标准错误。每行还包含 Unix 时间戳、会话标识、协议版本和截断标记。损坏的行会跳过，未写完的行等到换行后再显示。

每个进入统一执行入口的调用结束时追加一条记录，涵盖现有 48 个工具。并发时按写入顺序显示。SDK 在此之前拒绝的未知工具和无效参数不会入日志。输入保留请求的项目编号及入口补全的参数，外层 `project_id` 标明选中的项目，输出保留结构化结果。每条新记录包含 `ts`（Unix 秒）和 `time`（本机时区 ISO-8601，含毫秒和时区偏移，如 `2026-12-18T22:30:00.123+08:00`）；`calls` 文本视图显示完整日期时间 `YYYY-MM-DD HH:MM:SS`，只有 `ts` 的旧记录仍可读取。`--since`/`--until` 按本地时间过滤（仅有日期的 `--until` 包含当天，两者均包含边界），`--errors` 只显示 `ok` 为 `false` 的记录。`duration_ms` 包括本机处理和实际发生的 SSH 等待，不计线程池排队、日志写入、MCP 消息传输和 Agent 推理。日志无法写入时工具仍正常返回或报告原始错误。

### 日志路径、开关与隐私

日志默认开启，保存在 MCP 安装目录下的 `logs/call-log.jsonl`，不再随 `CODEX_HOME` 改变默认位置。重装或升级 MCP 时请保留该 `logs/` 目录；它不参与项目同步。以下变量由 **MCP 服务进程** 读取。修改启动环境后请重启服务。只在 MCP 客户端中设置变量无法改变已运行服务的写入行为。自定义日志位置时，查看器也要使用相同路径。

| 环境变量 | 默认值 | 作用 |
|---|---|---|
| `SSHLAB_MCP_TIMINGS` | 关闭 | 设为 `1` 时为每次工具调用向标准错误写一行分阶段计时 |
| `SSHLAB_MCP_CALL_LOG` | `on` | 设为 `off`、`0`、`false`、`no` 或 `disable` 关闭记录，忽略大小写 |
| `SSHLAB_MCP_CALL_LOG_PATH` | `logs/call-log.jsonl`（MCP 安装目录下） | 文件绝对路径；相对路径相对于用户配置下 `sshlab-mcp/` |
| `SSHLAB_MCP_CALL_LOG_ARGS_MAX` | `16384` | 输入的 JSON 文本字符上限 |
| `SSHLAB_MCP_CALL_LOG_RESULT_MAX` | `65536` | 输出的 JSON 文本字符上限 |
| `SSHLAB_MCP_CALL_LOG_MAX_BYTES` | `31457280` | 日志文件大小硬上限（30 MiB）；更大值会被钳制为 30 MiB，非法或非正值回退默认 |
| `SSHLAB_MCP_CALL_LOG_RETENTION_DAYS` | `30` | 超龄记录自动清理天数；`0` 只关闭按时间清理，大小上限仍生效 |
| `SSHLAB_MCP_CALL_LOG_CLEANUP_HOURS` | `24` | 完整清理周期（小时，最小 1）；非法或非正值回退默认 |

输入与输出的字符上限独立生效，`0` 取消对应限制，无效值使用默认值。按脱敏后完整 JSON 文本的字符数计算，UTF-8 字节数可能更大。超限字段改存文本前缀，附加 `...[truncated N chars]`，并将 `args_truncated` 或 `result_truncated` 设为 `true`。日志截断和脱敏只影响本机副本。

**请将日志作为本机敏感文件保管。** 它可能包含读取的代码、配置片段、文件差异和训练日志。写入前会遮盖疑似密码、密钥、令牌、认证头等字段，可能整体省略敏感文件或文本。自动识别无法覆盖所有自由文本。程序不会向服务器发送调用日志。请将日志保留在受保护且不参与同步的本机目录中，必要时用 `SSHLAB_MCP_CALL_LOG=off` 关闭记录。

日志默认最多 30 MiB。超限时按字节定位到文件尾部，保留能放入约 80% 容量的完整记录，并为本次追加预留空间。单条记录过大时先截短输入和输出，仍放不下才跳过。新记录带 `event_id`，查看器在日志被替换后会查找上次读取的位置。已被裁掉的记录无法补读，旧格式日志缺少编号时可能重显。

服务启动及写入时检查清理周期，默认每 24 小时清理超过 30 天的记录。达到 1 MiB 的日志在后台逐行筛选，筛选期间可继续写入。提交清理结果前会核对文件并合并新增记录，遇到并发裁剪则放弃过时的清理结果。查看器不触发清理。

写入与替换使用同目录的 `.lock` 协调，`.maintained` 记录上次清理时间。清理需要同目录临时空间，准备好完整文件后再替换原文件。磁盘空间不足或锁等待超时时，工具调用仍可返回。`server_diagnose` 的 `call_log` 显示当前进程的跳过条数、清理异常、次数和累计毫秒数。服务重启后计数归零。

### 分阶段计时

在服务进程设置 `SSHLAB_MCP_TIMINGS=1` 即可启用。每行 `sshlab_timings` 含工具名、是否成功、结构化结果的 UTF-8 字节数及下列时间，不含路径、参数和结果正文。标准输出继续专用于 MCP。

| 字段 | 计时范围 |
|---|---|
| `queue_ms` | 本机线程池排队 |
| `config_ms`、`database_ms` | 项目及服务器配置处理、数据库连接与读写代码段 |
| `ssh_connect_ms`、`remote_ms` | 建立 SSH 和初始化远端工作进程、远端请求及响应 |
| `serialize_ms`、`calllog_ms` | 组装响应和计算字节数、记录调用 |
| `total_ms` | 从进入线程池队列到完成本机日志处理，含未单独计时的业务逻辑 |

计时不包括客户端、模型推理或 MCP 消息往返。启用后会额外编码结果以测量大小，失败时字节数可能为空。默认关闭。
