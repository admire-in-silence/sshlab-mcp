---
name: sshlab-mcp
description: >-
  通过已接入的 sshlab_mcp 服务巡检远端工作区、检索或同步代码、续传与校验大文件、
  管理 Python 训练、查日志和实验产物，或排查这些操作的 SSH/MCP 故障。
  纯本地写作和代码分析无需使用。
---

# sshlab-mcp 远端工作流

从当前项目规则读取目标。用 `project_list` 核对项目和分组，再向 `server_list` 传入该 `project_id` 核对别名和有效权限。后续每次调用都显式传同一组 `project_id` 和 `server_id`。目标不明或与规则冲突时先核实。仅按用户要求更改默认服务器。

写入、传输或执行前先用 `workspace_status(source="live")` 确认远端根、解释器和资源符合项目要求。仅查本机时，对支持 `source` 的查询显式传 `source="cache"`，说明 `workspace_status` 返回的 `checked_at` 和 `stale`。无缓存时说明尚未核实。

## 1. 巡检和检索

先看 `workspace_status` 和 `workspace_list`。按范围选 `workspace_tree`、`search_symbols`、`search_config` 或 `search_files`。仅查缓存时避开实时文本搜索和读取。允许联网时用 `read_symbol` 或分页 `read_file` 取所需片段。有 `file_changes` 时用 `workspace_changes` 查具体变化。

报告服务器、分组、相对路径及结果时效。索引不完整时注明范围，不据此断言文件不存在，也不定时扫描整个项目。

## 2. 定向同步

确认 `READ` 和 `SYNC`。对指定分组和组内相对路径执行 `sync_preview`。目标不存在时核对新建清单。两端已有文件且内容不同时，逐个用 `sync_diff` 审阅，注意差异始终按本机到远端展示。

获准写入后，沿用分组、文件列表、方向和返回的 `preview` 调用 `sync_apply`。仅在明确同意覆盖后传 `replace=true`。对照 `verified` 和 `unchanged` 核对结果。文件变更或批次中断后重新预览。

## 3. 大文件传输和续传

确认方向和允许的路径。用 `transfer_preview` 看空间、断点及 `action`。`exists` 时检查 `identical`，内容相同可直接报告，覆盖不同内容须取得授权并以 `replace=true` 重新预览。仅对 `create`、`resume` 或已授权的 `replace` 用原参数和 `transfer_id` 调用 `transfer_start`。

中断后先查 `transfer_status`，确认可恢复再用原编号 `transfer_resume`。保留 `.sshlab-mcp-*.part`。已入队的传输以 `complete` 和最终 SHA-256 一致为准，需独立复核时用 `transfer_verify` 检查 `verified`。

## 4. 训练、监控和产物

仅在用户要求训练且具备 `READ` 和 `EXECUTE` 时，核实脚本、参数、工作目录、GPU 和输入后调用 `job_start`。保存提交、任务和实验编号。用 `monitor_status` 看本机监控，用 `job_status` 核对真实状态及日志。`monitor_stop` 只暂停本机监控。仅按明确要求调用 `job_stop`，之后继续核对退出记录。

提交结果不明或仍在运行时，先按原编号查询，必要时用 `job_list(source="live")` 对账。只有用户明确要求另开同参任务才传 `allow_duplicate=true` 并用新提交编号。确认 `job_status` 返回 `returncode=0`，再按实验编号用 `experiment_artifacts(source="live")` 核实预期产物。

## 5. 连接与状态异常

复查项目、别名及权限。先用 `server_diagnose(source="cache")` 检查本机完整性。可联网时再用 `server_diagnose(source="live")` 或 `server_test` 核实连接和路径。主机密钥变更或权限不足时停止相关操作，说明需核实的项目。超时后先查原任务或传输记录。

在服务源码安装目录可用 `bash sshlab-mcp.sh calls -n 20 --errors` 查看最近失败调用。只报告脱敏结论。恢复后重新核实目标和原操作结果，再决定下一步。

参数以当前服务的工具签名和同版本安装目录的 `docs/API.md` 为准。需要查阅主分支文档时，可按任务选择[安装说明](https://github.com/admire-in-silence/sshlab-mcp/blob/main/README.md)、[使用指南](https://github.com/admire-in-silence/sshlab-mcp/blob/main/docs/GUIDE.md)、[接口手册](https://github.com/admire-in-silence/sshlab-mcp/blob/main/docs/API.md)、[本机状态](https://github.com/admire-in-silence/sshlab-mcp/blob/main/docs/DATABASE.md)或[升级与恢复](https://github.com/admire-in-silence/sshlab-mcp/blob/main/docs/UPGRADE.md)。
