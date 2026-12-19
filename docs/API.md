# sshlab-mcp 接口手册

[使用说明](GUIDE.md) · [数据库](DATABASE.md) · [连接示例](../examples/servers.example.toml) · [测试报告](TEST_REPORT.md)

本机进程由 [launch.py](../src/launch.py) 启动，通过标准输入输出提供 48 个工具。以下签名列出参数及 JSON 默认值，无默认值的参数必填。MCP 调用请传 JSON 对象，遵循工具发现返回的输入类型。保留 V2.1 的 43 个接口，新增 `project_list` 及配置类工具 `config_status`、`client_config`、`project_add`、`server_add`，规格中的 `submit_training`、`training_status`、`training_history`、`pause_monitor`、`resume_monitor` 分别由 `job_start`、`job_status`、`job_list`、`monitor_stop`、`monitor_start` 实现。

## 调用约定

- 所有工具支持可选的 `project_id`。传空值时按 MCP 启动目录选择最近的已登记父项目。显式选择仅影响本次调用。未匹配的目录可先调用 `project_list`、`server_list`。其余操作必须明确选择项目。连续操作应同时传相同的项目编号与服务器别名。
- 空的代码工作区使用项目的 `primary` 分组。默认代码查询路径与训练工作目录取该分组远端目录。所有索引、队列及通知均按项目和服务器分开。

- `server_id` 为本机别名，空值通常选择默认服务器。建议先调用 `server_list`，后续显式绑定同一别名。远端路径均相对选中项目在该服务器的 `remote_root`，用正斜杠，不含父路径、隐藏路径或符号链接。同步路径相对组根。本机路径通常相对项目根。
- `source="cache"` 只查本机，`live` 实时核验。`auto` 对索引查询复用 60 秒内完整快照，超时按需刷新。`workspace_status`、`server_diagnose` 和实验状态类查询仅显式 `live` 才访问远端。`job_list`、`list_directory` 的 `auto` 按实时查询处理。读取文本与实际写入始终实时核对。
- `detail_level` 可取 `compact`、`detail`、`full`。默认返回简明结果。`limit=0` 应用模式默认值。普通列表每页最多 500 项，紧凑模式下搜索默认 15 项。文本最多 5000 行，三种模式的单页字符预算分别为 4000、16000、64000。紧凑模式文本默认 60 行，较长单行可跨页。列表还受字符预算约束，至少保留一个完整条目。
- `has_more=true` 时原样保留参数，用 `next_cursor` 作为 `cursor`。游标绑定结果版本或扫描记录。版本改变须从头查询。`full` 仍然分页。`truncated` 标记当前页是否省略后续内容，`complete` 另表示底层覆盖完整性。`snapshot_version` 可能是工作区版本或响应摘要，不用来授权写入。
- 本机目录、索引检索、变更记录、传输、监控、缓存训练列表和实验列表的翻页游标绑定当前项目、服务器和查询条件。更换范围、过滤条件或展示级别时请重新查询。索引重建、配置修订、变更历史裁剪，以及详细目录中文件核验时间变化，也可能需要从第一页重读。

- 索引查询留意 `verified`、`stale`、`complete` 和 `warning`。时间字段为 Unix 秒，`mtime_ns`、`ctime_ns` 为纳秒。`auto` 刷新失败会提示旧快照，`live` 不完整时单独返回警告。查询中的 `refresh_cursor` 专用于 `workspace_refresh`，与阅读分页游标分开。扫描中断或范围变化见[恢复指南](UPGRADE.md)。
- 有待提醒的变化时，下一次对应服务器的调用可附带 `file_changes`，含分类数量、最多三条路径及 `through`。`workspace_changes` 直接展示的条目不重复提醒。通知按会话消费，首轮建库静默，不主动发起 SSH。
- 结构化客户端从 `structuredContent` 取完整单页，`content` 只保留提示。旧协议或设置 `SSHLAB_MCP_TEXT_ONLY=1` 时从 `content[0].text` 解析 JSON。先检查 `isError`，再检查 `warning`、`journal_warning` 和任务状态。网络错误或超时后先查原编号，禁止据此推断写入未发生。

## 权限与边界

| 能力 | 适用范围 |
|---|---|
| `INDEX` | 工作区配置、刷新、目录树、变更与缓存查询。单独启用只采集元数据 |
| `READ` | 读取内容、训练状态、指标、实验详情与比较。结构检索、工作区详细变更及索引内容校验同时需要 `INDEX` |
| `SYNC` 与 `READ` | 代码预览、差异与确认后的定向写入。仅限登记的代码分组及后缀，受保护路径和 `search_python_only` 不可同步 |
| `UPLOAD` 或 `DOWNLOAD` | 大文件预览、启动、恢复及复核按原方向鉴权。取回小结果和校验实验权重另需 `READ` |
| `EXECUTE` | 指定训练的启动和停止。启动另需 `READ` 获取实际输入。权限不代替用户授权 |

`servers.toml` 中省略 `permissions` 时保留旧版能力。新项目省略权限时只有 `READ` 和 `INDEX`。实际权限取服务器、项目和对应 `targets` 的交集。基本状态、诊断、队列暂停等操作单独处理。没有通用删除、任意命令执行或改动服务器环境的接口。服务器登录账号的实际权限仍然适用。

## 配置与接入

以下工具只读写本机配置，不需要已选择的项目、服务器或 SSH 连接。`server_id` 参数仅为统一签名保留，不会切换服务器。配置工具同样进入统一调用日志。

### `config_status`

`config_status(server_id="", project_id="")`

返回本机配置路径、`servers.toml` 与 `projects.toml` 状态、`~/.sshlab-mcp/dsh.json` 是否存在、已登记服务器别名（含凭据是否已配置）和项目编号。只返回非敏感字段，不返回主机、用户名或密码。

### `client_config`

`client_config(server_id="", project_id="")`

返回当前安装的 stdio 命令与 `args`、通用的 `mcpServers` JSON 片段、Codex `[mcp_servers.sshlab_mcp]` TOML 片段和配置路径，供其他 agent 接入或生成客户端配置。

### `project_add`

`project_add(new_project_id, local_root, remote_root, python, servers, name="", primary="src", local_code=".", remote_code="src", datasets="", permissions=null, server_id="", project_id="")`

登记一个新项目，不连接 SSH。`new_project_id` 不能与已有项目重复。`local_root` 必须已存在，`.` 和相对路径按客户端启动服务时的工作目录解析。DSH 网页登记只接受绝对路径。`servers` 必须是已登记的服务器别名数组。`permissions` 在默认 `READ` 与 `INDEX` 之外追加能力。省略 `name` 时使用本机目录名。

### `server_add`

`server_add(alias, host, username, port=22, name="", permissions=null, server_id="", project_id="")`

登记服务器连接的非敏感字段；`permissions` 省略时启用全部能力。不能通过 MCP 传入密码，返回中的 `credential_configured=false` 表示仍需用户在本机终端运行 `bash sshlab-mcp.sh passwd <alias>` 录入 SSH 密码，之后用 `server_test` 验证。

## 项目、服务器与诊断

### `project_list`

`project_list(server_id="", project_id="")`

只查本机。返回已登记项目的编号和名称，以及当前选中项目的相对目录映射、主分组、项目权限上限和工作区名称。保留的 `server_id` 不执行切换。查看实际权限请调用 `server_list`。

### `server_list`

`server_list(server_id="", project_id="")`

只读本机服务器别名和默认选择。参数统一保留，已选择项目时返回其可用别名与有效权限，未选择项目时返回已配别名，不返回登录参数。

### `server_test`

`server_test(server_id, project_id="")`

新建 SSH 连接，核实工作目录和解释器，返回资源状态。

### `server_switch`

`server_switch(server_id, project_id="")`

仅在明确要求时调用。测试通过后持久化当前 Windows 用户的默认服务器，已入队任务仍绑定原服务器。

### `server_overview`

`server_overview(server_id="", all_servers=false, sections=null, project_id="")`

本机队列、上次连接、异常、工作区和实验汇总。可用 `sections` 数组按需选择 `workspace`、`jobs`、`transfers`、`monitor`、`experiments`、`incidents`，省略时全部返回，空数组会报错。`jobs` 给出 `total`、`running`、`failed`、`unresolved`，排除重复复用的提交。`monitor` 和 `transfers` 各给出 `total`、`active`、`paused` 和 `blocked`。这些数量来自本机记录，实时状态仍需单独核实。`all_servers=true` 返回当前项目分服务器的 `servers`。

### `server_diagnose`

`server_diagnose(server_id="", source="cache", project_id="")`

本地完整性检查。`live` 额外检查 SSH、解释器、磁盘和 GPU。先看 `integrity_ok`、`connected` 和 `workspace_ok`。`call_log` 显示本进程累计的跳过条数 `skipped`、清理异常次数 `cleanup_errors`、清理尝试次数 `cleanups` 和清理总耗时 `cleanup_ms`。

## 工作区与文件变化

### `workspace_status`

`workspace_status(server_id="", source="cache", project_id="")`

默认从本机读取上次探测时间和索引数量。`live` 额外查询远端资源，不扫描文件。

### `workspace_list`

`workspace_list(server_id="", detail_level="compact", limit=0, cursor="", project_id="")`

列出工作区根路径、状态和条目数。`detail` 可查看规则、版本和待续扫游标。

### `workspace_configure`

`workspace_configure(workspace_id, root="", rules=null, enabled=null, notify=null, reset_index=false, server_id="", project_id="")`

增改本机工作区，新增时需 `root`。`enabled=false` 停用。省略启用和提醒设置时沿用原值，新建默认开启。根、深度、路径过滤或单文件模式变化时重建该范围的本地索引。`reset_index=true` 可显式重建。调整扫描预算保留快照，配置更新会使旧扫描游标失效。任务和实验始终保留。

### `workspace_refresh`

`workspace_refresh(workspace_id="", path="", cursor="", hash_small=false, server_id="", project_id="")`

按需刷新工作区或其子路径。`hash_small=true` 强制重新校验范围内小文件。部分扫描返回 `scan_id`、`status` 和 `next_cursor`。续扫按游标中原有范围恢复。大目录跨页时可短暂复用名称，仍检查目录身份、文件状态，并在提交前逐项复核。遇到 `unstable` 时用返回的游标重扫该范围。

### `workspace_tree`

`workspace_tree(workspace_id="", path="", depth=2, source="auto", detail_level="compact", limit=0, cursor="", server_id="", project_id="")`

获取 `entries`。深度 1 至 64，默认 2 层，紧凑模式默认最多 30 项。缓存仅覆盖已索引范围。`detail` 和 `full` 中的 `last_seen_at`、`last_seen_scan_id` 合并完整扫描与单条观测。`last_verified_at` 单独记录最近的内容校验。

### `workspace_changes`

`workspace_changes(workspace_id="", after=0, detail_level="compact", limit=0, cursor="", server_id="", since=0, project_id="")`

按新到旧列出本机 `changes`。`after` 排除该序号及更早记录，`since` 为 Unix 秒下限。`detail` 增加可核实的函数与配置差异。

## 检索与阅读

### `list_directory`

`list_directory(path=".", server_id="", source="live", detail_level="compact", limit=0, cursor="", project_id="")`

列一级目录。首次实时请求会尝试刷新对应的普通工作区一级索引，缓存只列已索引项目。实时目录和实时文本搜索逐页复核前缀，末页才返回精确 `total`。

### `search_files`

`search_files(path="", pattern="*.py", needle="", server_id="", source="auto", detail_level="compact", limit=0, cursor="", project_id="")`

按文件通配模式查 `hits`。非空 `needle` 在远端按字面文本匹配，返回文件、行号和短片段，不能使用 `cache`。

### `search_symbols`

`search_symbols(query, kind="any", workspace_id="", path="", source="auto", detail_level="compact", limit=0, cursor="", server_id="", project_id="")`

查询 Python 定义。`kind` 允许 `any`、`class`、`function` 或 `import`。详细模式含参数、基类、文档和调用信息。

### `search_config`

`search_config(query, workspace_id="", path="", source="auto", detail_level="compact", limit=0, cursor="", server_id="", project_id="")`

按 YAML 或 JSON 字段名检索，支持 `learning_rate`、`batch_size` 等常见别名。返回真实键名、值和可用的行号。

### `read_file`

`read_file(path, line=1, tail_bytes=0, server_id="", detail_level="compact", limit=0, cursor="", project_id="")`

实时读取 UTF-8 文本。`line` 从 1 开始，小文件最大 2 MiB。`tail_bytes` 非零时读取最多末尾 64 KiB。

### `read_symbol`

`read_symbol(path, symbol, detail_level="compact", limit=0, cursor="", server_id="", project_id="")`

按完整限定名（如 `Model.forward`）从实时文件中提取唯一符号，可分页。

### `compare_files`

`compare_files(left, right, detail_level="compact", limit=0, cursor="", server_id="", project_id="")`

实时读取两个远端文件，返回哈希、统一差异和结构变化预览。

### `compare_configs`

`compare_configs(left, right, detail_level="compact", limit=0, cursor="", server_id="", project_id="")`

按字段对比两个实时 YAML 或 JSON 配置。结构解析失败需检查警告。

## 代码同步与小型结果

### `sync_preview`

`sync_preview(group, paths, direction="push", server_id="", detail_level="compact", project_id="")`

比较明确给出的 1 至 25 个文件，每个至多 2 MiB。保留 `preview`。紧凑模式只展示差异与相同数量。

### `sync_diff`

`sync_diff(group, path, server_id="", detail_level="compact", limit=0, cursor="", project_id="")`

比较一个已存在的本地及远端文件，方向始终为本地到远端。另报告规范化 BOM 和换行后的结果。

### `sync_apply`

`sync_apply(group, paths, preview, direction="push", replace=false, server_id="", project_id="")`

按原预览参数重新核实源与目标。不同内容须先审阅并获明确覆盖授权。逐项返回 `verified`，批次中断后先重新预览。

### `fetch_result`

`fetch_result(path, server_id="", project_id="")`

取回一个小型日志、报告或图片，至多 2 MiB。保存到项目 `results` 下按服务器隔离的目录，返回位置和 SHA-256，禁止覆盖。

## 训练与监控

### `job_start`

`job_start(script, args, gpus, cwd="", monitor=true, interval_seconds=null, server_id="", submission_id="", allow_duplicate=false, experiment_id="", config_path="", dataset_manifest="", split="", seed=null, artifact_paths=null, project_id="")`

仅提交已授权的训练。`args` 为字符串数组，`gpus` 如 `"0,1"`，脚本与目录相对远端根。保存实验、提交和任务编号。重复调用优先找回。

### `job_status`

`job_status(job_id, tail_bytes=8192, server_id="", detail_level="compact", project_id="")`

实时核验指定任务，日志尾最多 32 KiB。紧凑模式保留退出码、关键指标、错误片段和警告。结束后尝试关联产物。

### `job_list`

`job_list(server_id="", detail_level="compact", limit=0, cursor="", source="live", project_id="")`

`live` 查询远端登记并核对本机已知提交，`cache` 查询本机提交。`result` 默认最近 5 条。Linux 上实时列表仍枚举目录并核对回执文件。仅最近 2,048 项中已结束且元数据一致的任务可复用解析结果，最长 60 秒。`job_status`、找回提交和停止任务始终重新核验。

### `job_stop`

`job_stop(job_id, server_id="", project_id="")`

仅获授权后向身份匹配的托管进程组请求终止。收到 `stop_requested` 后仍需查询退出记录。

### `monitor_start`

`monitor_start(job_id, interval_seconds=null, server_id="", project_id="")`

先实时核对任务，再启动、恢复或调整本机监控。固定间隔允许 15 至 86400 秒。

### `monitor_status`

`monitor_status(job_id="", server_id="", detail_level="compact", limit=0, cursor="", project_id="")`

本机 `tasks`、`worker_running` 和 `notifications`。默认 5 项及最近 3 条通知。

### `monitor_stop`

`monitor_stop(job_id, server_id="", project_id="")`

仅暂停本机监控，远端训练继续。

## 大文件传输

### `transfer_preview`

`transfer_preview(local_path, remote_path, direction, sha256="", server_id="", replace=false, chunk_mib=null, project_id="")`

实时核验源、目标、分块与空间。返回 `action`、`transfer_id`、`size` 和 `saved`。同尺寸既有目标默认比较双方哈希。

### `transfer_start`

`transfer_start(local_path, remote_path, direction, transfer_id, sha256="", server_id="", replace=false, chunk_mib=null, project_id="")`

用原预览编号及同一组参数再次校验后排队，返回 `task` 和 `worker_running`。

### `transfer_status`

`transfer_status(transfer_id="", server_id="", detail_level="compact", limit=0, cursor="", project_id="")`

查看本机进度或最近 5 项。核对 `tasks[].state`、`detail.bytes`、`detail.sha256` 和异常。

### `transfer_pause`

`transfer_pause(transfer_id, server_id="", project_id="")`

保留断点，在当前操作后暂停。进入 `publishing` 时等待发布结果。

### `transfer_resume`

`transfer_resume(transfer_id, server_id="", project_id="")`

按原编号重新入队。后台核对源身份、目标、前缀及分块，入队响应只代表本地状态。

### `transfer_verify`

`transfer_verify(transfer_id, server_id="", project_id="")`

实时重算并比较两端完整 SHA-256，返回 `verified`、`source_sha256` 和 `target_sha256`。两端都需存在。

## 实验追溯

### `experiment_create`

`experiment_create(name, split="", seed=null, artifact_paths=null, server_id="", project_id="")`

本机创建实验草稿，返回 `experiment_id`。`artifact_paths` 是输出文件或目录的字符串数组。

### `experiment_list`

`experiment_list(server_id="", detail_level="compact", limit=0, cursor="", artifact_path="", project_id="")`

分页查看本机实验。可用完整相对路径 `artifact_path` 从已关联权重或结果反查实验。

### `experiment_status`

`experiment_status(experiment_id, server_id="", source="cache", project_id="")`

默认读取本机状态。`live` 对已关联训练核实状态。未提交的草稿只有本机状态。

### `experiment_details`

`experiment_details(experiment_id, server_id="", snapshot_path="", detail_level="compact", limit=0, cursor="", project_id="")`

返回元数据、提交信息和冻结输入清单。传入 `snapshot_path` 时先核验快照哈希，再分页读历史文本。

### `experiment_compare`

`experiment_compare(left, right, server_id="", detail_level="compact", limit=0, cursor="", project_id="")`

`left`、`right` 为同一服务器的两个实验编号，比较冻结来源、环境、划分和配置字段。

### `experiment_artifacts`

`experiment_artifacts(experiment_id, server_id="", source="cache", paths=null, detail_level="compact", limit=0, cursor="", verify_paths=null, project_id="")`

默认读本机记录。已关联任务可用 `live` 刷新，`paths` 追加关联，`verify_paths` 指定需要重算哈希的已关联权重。变动或缺失时保留历史证据并警示。

### `experiment_metrics`

`experiment_metrics(experiment_id, server_id="", detail_level="compact", limit=0, cursor="", project_id="")`

已采集的损失和评测数值。`step=-1` 表示未标明迭代，`source` 区分日志和评测文件。

## 工作区规则

`rules` 按字段合并。`include` 和 `exclude` 接受通配模式数组，`single=true` 限定单个文件，`hash_small` 决定是否校验符合大小要求的内容。仅可在工作区范围内缩小搜索，工作区设置不授予其他能力。数据集默认深度 1，额外范围须另建工作区。`runs`、`experiments`、`evaluations`、`uploads` 仅跟踪登记项。

| 参数 | 通用默认值 | 可选范围 |
|---|---:|---:|
| `max_files` | 5000 | 1 至 100000 |
| `max_scan_duration` | 25 秒 | 1 至 120 秒 |
| `max_directory_entries` | 10000 | 1 至 100000 |
| `max_response_size` | 524288 字节 | 1024 至 2097152 字节 |
| `max_hash_size` | 2097152 字节 | 0 至 2097152 字节 |
| `max_concurrent_scans` | 1 | 1 至 4 |
| `max_depth` | 32 | 0 至 64 |

## 实际调用示例

只用本地索引查训练入口时，调用 `search_symbols`。

```json
{"project_id":"demo","server_id":"lab","workspace_id":"src","source":"cache","query":"train_pipeline","kind":"function","limit":5}
```

需要重新核实时，调用 `workspace_refresh`。后续用 `workspace_changes` 的 `detail` 查看差异。

```json
{"project_id":"demo","server_id":"lab","workspace_id":"src","path":"src/configs"}
```

用 `sync_preview` 核对代码，只在已审阅并授权后才传原参数及返回的 `preview` 给 `sync_apply`。

```json
{"project_id":"vision","server_id":"lab","group":"backend","paths":["train.py"],"direction":"push"}
```

大文件的 `direction` 必填，`push` 上传、`pull` 下载。`chunk_mib` 可取 1、2、4。省略时新传输使用 4 MiB，已有未完成任务沿用原分块大小。`sha256` 如已知则传完整 64 位十六进制串。用 `transfer_preview` 预览，`action=exists` 时先看 `identical`。合法的创建、续传或获授权替换，用相同参数加 `transfer_id` 启动。受限目录和后缀见[传输说明](GUIDE.md)与 [bulk.py](../src/bulk.py)。

```json
{"project_id":"vision","server_id":"lab","local_path":"archives/example.zip","remote_path":"incoming/example.zip","direction":"push","chunk_mib":1}
```

训练、传输、实验和提交编号为 32 位小写十六进制。`job_start` 使用独立参数列表，`config_path` 和 `dataset_manifest` 指向本次真实输入，`split` 和 `seed` 用于记录实际划分和随机种子。状态不明时先查原任务。只在明确授权另开同参实验时传 `allow_duplicate=true` 并使用新编号。`finished` 时必须检查整数退出码，成功为 0。`monitor=false` 关闭本次自动启动监控，不会终止已经运行的监控。
