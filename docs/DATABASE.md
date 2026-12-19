# sshlab-mcp 的本机 SQLite 状态库

[使用说明](GUIDE.md) · [接口手册](API.md) · [迁移与恢复](UPGRADE.md)

新项目按 `~/.codex/sshlab-mcp/state/<project_id>/servers/<scope>/tasks.sqlite3` 分库。若指定 `CODEX_HOME`，它替换 `~/.codex`。每个目录同时存放该项目和服务器的终端日志、调度锁及请求锁。远端训练登记在 `<runs>/sshlab_mcp/<scope>/<任务号>/`。数据集、源码及显式目标文件是否共享，取决于实际目录映射。

`scope` 包含服务器别名和身份摘要。新项目的摘要绑定服务器地址、端口、用户、远端根、解释器、项目编号和本机项目根。旧项目通过 `v21_state` 沿用原来的状态目录和身份算法。凭据按登录身份复用，保留已有的兼容设置。主机密钥另行核验。更改连接身份时请保留旧库，禁止清空身份字段。

[ledger.py](../src/ledger.py) 定义兼容表和调用入口，[schema.py](../src/schema.py) 定义其余结构、迁移、保留策略和并发控制。本版 `PRAGMA user_version=21`，以下 24 张业务表不计 SQLite 内部表。时间通常为 Unix 秒，带 `_ns` 的时间为纳秒。文件大小、分块长度和偏移为字节。布尔值以 0 或 1 存放。

## 2026 年 12 月 19 日历史分页

数据库版本保持 21。初始化时按需补齐 6 个索引和 13 个触发器。`by_work_history`、`by_job_history`、`by_experiment_history` 支持稳定排序，相同时间的记录再按编号排序。`by_artifact_path` 用于按产物路径筛选，`by_job_state` 和 `by_work_state` 用于汇总数量。首次为大库建立索引需要额外时间和磁盘空间。

[历史查询](../src/history.py)在同一个读事务中取得总数、修订号和当前页。程序只将当前页需要的任务转为 Python 对象。总数统计和较深页码的偏移仍可能扫描多条索引记录。游标随项目配置、服务器、数据库身份、筛选条件、详情级别和相关数据修订号变化而失效。

## 2026 年 12 月 18 日查询优化

状态库版本保持 21。按需添加 `events(delivery,seq)`、`training_events(job_id,seq)`、`transfer_events(transfer_id,seq)` 和 `submissions(remote_task_id)` 四个索引。已初始化的库在身份校验通过后可直接读取。工具请求结束时关闭复用连接，后台队列进程在退出时关闭连接。

对没有新变更的会话只读提醒进度。确需投递时，在写事务内再次核对该会话的进度。分块记录和相应传输进度一起提交。若进程中断，已有分块可能领先于记录，续传前会重新校验并重建已核实的分块信息。

### 分页与训练历史

本机目录和变更查询在同一读事务内核对版本、计算总数和读取指定页。变更记录按序号追加并从旧端裁剪，游标核对筛选结果的数量和两端序号。详细目录额外检查文件核验时间。索引检索在进程内保留至多 16 组、合计 16 MiB 的编码结果块。结构解析按扩展名及 SHA-256 复用至多 128 份、合计 8 MiB 的解析数据，不以原文作为缓存键。两类上限针对缓存数据，查询时另有临时开销。

实时训练列表一次读取本机尚可变化的提交与实验，状态不同的任务才进入写事务。未变的运行状态不会因列表查询刷新 `submissions.updated_at`。已结束的本机记录仍受终态保护，实时结果显示此次核验所得的退出码。

## 读写与恢复原则

- 每个连接启用外键和 15000 毫秒忙等待。状态库使用 WAL。同一进程以库为单位排队写入，跨进程以 `BEGIN IMMEDIATE` 串行化事务。SSH、文件分块传输和长时间校验在关键写事务外完成。
- 任务暂停、恢复、切换周期时递增 `work.revision`。后台只有在任务仍激活且修订号一致时才能写回结果。队列状态、调度镜像、关联事件和结束通知共同提交。等待投递的终端事件可随后台恢复补发。
- 连接时检查 `servers.scope`，首次通过严格 SSH 校验后登记主机公钥摘要。数据库从低版本升级前备份。遇到更高版本拒绝原地降级。在登记项目内执行 `bash sshlab-mcp.sh doctor --all` 检查完整性与外键，实际检查 SSH 须显式使用 `--live`。
- 本机保存路径、参数、快照和状态。数据库、备份、运行日志及配置均按私有资料保护。禁止把凭据放入训练参数、源代码或配置快照。Windows 凭据管理器单独保存登录密码。

## 连接与版本

### `schema_version`

结构版本和安装时间。与 PRAGMA user_version 同步。

`version, installed`

### `servers`

连接身份、核验过的主机公钥摘要和上次资源探测。

`scope, server_id, host_key, health, checked`

### `settings`

`defaults` 保存默认工作区名称、根目录、类型和过滤规则摘要。第一次读取 V2.1 的旧标记时保留有效快照。新增分组自动建档，变更路径会清除该范围的文件索引和扫描进度，保留启用、提醒、规则及历史记录。移除的分组标成 `retired:` 并从当前列表隐藏，重新加入沿用原设置。自定义工作区同名冲突时拒绝覆盖。

`page:work:watch`、`page:work:transfer`、`page:jobs`、`page:experiments`、`page:artifacts` 保存各类历史的修订号。`page:tree:<workspace_id>` 记录文件观测字段的变化，用于详细目录翻页。触发器与修改数据的事务一起提交或回滚。只读查询无需对全部历史重新计算摘要。

`full_scan:<workspace_id>` 保存最近一次非托管工作区完整扫描的 `[扫描编号, 完成时间]`。仅当完成时间与 `workspaces.verified` 一致时生效。该标记与工作区版本在同一事务发布，清理旧扫描历史不会使它失效。同一时钟刻度内完成的扫描按顺序发布，完整扫描使用略晚于已有观测的可表示时间，避免逐条重写无变化的文件。

`key, value`

## 工作区、快照与提醒

### `workspaces`

索引策略、范围、配置修订号及最近一次完整扫描的时间。

`workspace_id, root, policy, enabled, notify, rules, revision, snapshot_version, verified`

### `scan_state`

每次扫描的范围、资源消耗、恢复进度和已确认快照版本。

`scan_id, workspace_id, scan_scope, started_at, completed_at, scan_status, scanned_count, failed_count, unstable_count, cursor, error_summary, snapshot_version, revision, progress`

### `staging`

尚未发布的路径与元数据。主键为扫描号和路径，扫描记录删除时级联回收。

`scan_id, path, entry`

### `file_index`

工作区内路径唯一。纳秒时间和文件身份辅助判断变化，内容哈希独立记录。`structure` 为本机提取的结构。无变化的条目可沿用原行。查询目录详情时，若完整扫描标记比 `last_seen_at` 更新，就用它填充 `last_seen_scan_id` 和 `last_seen_at`。局部扫描、单文件核验与托管范围仍单独记录，内容校验时间 `last_verified_at` 不由完整扫描标记推断。

`id, server_id, workspace_id, relative_path, file_type, size, mtime_ns, ctime_ns, device_id, inode, content_hash, hash_algorithm, hash_status, last_seen_scan_id, last_verified_at, last_seen_at, structure`

### `file_changes`

有序变化记录。previous_path 用于可靠重命名，summary 保存可核实的结构差异。

`seq, workspace_id, kind, path, previous_path, created, scan_id, origin, notify, summary`

### `notification_state`

会话已经处理到的变化序号，每库独立。

`session, through, updated`

## 本机队列与训练

### `work`

旧版兼容的本机队列。watch 负责监控，transfer 负责传输。params 和 detail 是 JSON。

`id, kind, params, active, state, detail, due, updated, revision`

### `scheduler_jobs`

与 work 同一事务更新的调度信息，引用 work.id。

`id, kind, active, due, revision`

### `events`

本机终端通知队列。按 id 和 name 去重，delivery 记录投递结果。

`seq, id, name, title, message, created, delivery`

### `submissions`

训练提交号、实验号、远端任务号、参数签名、输入指纹和状态。`REUSED` 标记被已登记任务接管且未执行的本机预留，保留原编号映射，训练历史不重复列出。

`submission_id, server_id, experiment_id, script_path, script_hash, config_path, config_hash, git_commit, working_directory, command_arguments, gpu_config, task_status, remote_task_id, created_at, updated_at, signature, fingerprint, request`

### `training_metrics`

按任务号与迭代合并的监控观测。

`job_id, step, metrics, created`

### `training_events`

训练登记与监控状态变化，包含旧版任务。

`seq, job_id, state, created`

## 传输

### `transfers`

传输汇总，引用 work.id。方向、断点、来源身份和重试详情见 work。

`transfer_id, server_id, source_path, target_path, file_size, file_hash, chunk_size, total_chunks, completed_chunks, transfer_status, retry_count, created_at, updated_at`

### `transfer_chunks`

以传输号及字节偏移为主键的分块长度和摘要，引用 transfers。

`transfer_id, offset, length, sha256`

### `transfer_events`

传输状态变化，按 seq 排序，引用 transfers。

`seq, transfer_id, state, created`

## 实验

### `experiments`

实验、环境和可复核的输入摘要。training_task_id 唯一，草稿可为空。

`experiment_id, server_id, experiment_name, project_name, git_commit, code_hash, config_hash, dataset_manifest_hash, random_seed, environment_info, training_task_id, experiment_status, created_at, completed_at, metadata`

### `experiment_configs`

每个实验和路径一份冻结输入，含源码、配置及小型数据清单。content 用 zlib 压缩。

`experiment_id, path, sha256, content`

### `experiment_artifacts`

每个实验和产物路径的类型、元数据及可选实测哈希。

`experiment_id, path, kind, sha256, metadata, recorded`

### `experiment_metrics`

按实验、指标名、迭代和来源去重。来源可为日志或评测 JSON 路径。

`experiment_id, name, value, step, source, recorded`

## 运维

### `operation_events`

关键操作与异常的本机审计记录。

`seq, operation, ref, outcome, created`

### `recovery_records`

队列恢复、休眠后重核、提交找回等记录。

`seq, kind, ref, created`

## 如何判读状态

### 索引提交

`workspaces.revision` 保护配置，`snapshot_version` 保护已发布内容。`scan_state` 从 `running` 开始，预算耗尽为 `partial`，远端状态未确认时为 `unknown`，复核发现不一致时为 `unstable`。连续未变的元数据页暂存在内存中，累计达到 16,384 条、遇到变更页或需返回未完成状态时，将结果和对应进度一起写入暂存表及扫描记录。进程突然退出时，续扫会重读上次持久化之后的条目。完成时合并暂存表和最后一批内存记录，逐项复核后再发布。发生变化时重扫相应范围。只有完整且稳定、配置和版本仍一致的扫描可以在事务中更新 `file_index`、写入变化并提交 `complete`。没有覆盖的范围不能据此生成删除。读取单个文件只更新其观测值，不刷新整个工作区的核验时间。

首次快照不产生历史新增通知。`ADDED`、`MODIFIED`、`DELETED`、`RENAMED` 用于确认变化，`UNSTABLE`、`UNKNOWN` 表示待核实。重命名要求可靠的设备、文件标识和内容证据。`hash_status=metadata` 代表只见到元数据。`verified` 需结合最后哈希校验时间解读。仅靠大小和时间无法判定文件内容相同。

提醒只消费调用开始时已经存在的变化。按会话推进 `notification_state.through`，优先删除、配置、权重与评测。持续增长的日志、临时文件和本次已确认的同步或传输不会重复打扰。查看变化历史用 `workspace_changes`，不会主动轮询远端。

### 训练与实验

训练在启动前先提交本地 `PREPARED` 记录，再冻结已核验的输入并转为 `STARTING`。用参数签名找回尚未确认的同参提交，结合实际脚本、配置、Git 版本和环境计算输入指纹。远端以相同编号登记。连接中断标为 `UNKNOWN`，不据此再次启动。查明进程身份后为 `RUNNING`，有真实退出记录后区分 `SUCCEEDED`、`FAILED`、`STOPPED`。预检查拒绝会留下本地失败记录。无原库情况下找回的远程历史会明确标记缺少原始快照。

旧监控任务可独立存在，`work` 中没有某个编号并不证明远端无训练。实验输入通过 `experiment_id` 关联，来源文本解压后重新核对 SHA-256。`experiment_artifacts.sha256` 为空时尚无完整内容校验证据。已核验的产物变化后保留旧证据，需核对 `experiment_artifacts(source="live")` 的警告。日志缺少迭代时用 `step=-1`，不能当成最后一轮。

### 传输与发布

`queued` 之后可进入前缀校验、`copying`、`checking_source`、`checking_target`、`publishing` 和 `complete`。`paused` 保留断点，`retrying` 表示退避，`blocked` 需要核对原因。恢复以实际临时文件和重新核验的源前缀为准，必要时重建该任务分块摘要。发布响应丢失时复核正式目标。`completed_chunks` 属于进度摘要，成功依据为最终状态和双方完整 SHA-256。

## 历史维护

`SSHLAB_MCP_HISTORY_LIMIT` 默认 20000，最小 100。写入关键操作和扫描时按批触发维护，限制变化、已处理通知、操作、恢复、训练与传输状态历史和临时训练观测。过期会话游标、旧未完成索引扫描和已完成传输分块明细按 30 天窗口清理，已失效的暂存快照可提前回收。该限制不等于数据库文件大小上限。

任务主体、提交、完整实验及其输入、已登记的传输和未完成传输分块不会随索引重建清除。长期积累的实验快照与备份应单独评估磁盘占用。请通过工具维护状态，避免手工改表、复制运行中的单个主库文件或删除同名 WAL。
