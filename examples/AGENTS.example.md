## sshlab-mcp 远端操作

- 仅处理本地文件时无需连接。远端巡检、同步、传输、训练或排障时，使用服务 `sshlab_mcp`，按 `sshlab-mcp` 技能的对应流程操作。
- 先用 `project_list` 确认 `project_id="<project_id>"` 和代码分组，再用该项目的 `server_list` 核对 `server_id="<server_id>"` 和有效权限。后续每次调用显式传同一对编号，含预览、写入、续传和查询。仅按用户要求调用 `server_switch`。
- 远端写入限于 `<remote_root>`，训练解释器为 `<remote_python>`。保护原始数据、已有环境、他人目录和既有实验。禁止同步或执行 `<protected_dir>` 下的文件。
- 仅查本机时用 `workspace_status(source="cache")` 并说明时效。写入、传输或执行前先用 `workspace_status(source="live")` 核对根目录、解释器、磁盘及所需 GPU。目标不符时停下，不做定时全量扫描。
- 不在对话、日志、命令参数或仓库中披露凭据、完整连接信息和私有配置。主机密钥变化时暂停并请用户核实。
- 只同步点名的文件。先 `sync_preview`，两端已有差异时用 `sync_diff` 审阅，再按授权 `sync_apply`。覆盖不同内容须经用户明确同意，禁止全量镜像覆盖。
- 大文件先 `transfer_preview`，再用原参数和 `transfer_id` 调用 `transfer_start`。中断先查 `transfer_status` 再按原编号 `transfer_resume`，保留 `.sshlab-mcp-*.part` 分块，核对最终 SHA-256。
- 仅按用户要求启停训练。提交结果不明或仍在运行时先查原编号。仅在用户明确要求另开同参任务时用 `allow_duplicate=true`。用 `job_status` 的退出码和 `experiment_artifacts` 的产物判断结果。
- 在服务安装目录用 `bash sshlab-mcp.sh --project <project_id> --once` 查看本机进度。退出查看器和 `monitor_stop` 都不会停止远端训练。
