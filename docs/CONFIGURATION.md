# 从接入 sshlab-mcp 到首次巡检

[安装](../README.md#安装) · [客户端接入](MCP_CLIENTS.md) · [使用说明](GUIDE.md) · [接口手册](API.md) · [项目规则模板](../examples/AGENTS.example.md) · [技能模板](../examples/sshlab-mcp/SKILL.md)

第一次使用，按 **接入客户端 → 登记服务器 → 登记项目 → 验证连接** 操作。已经能查询远端项目，想让 Agent 在新会话里自动选对项目和流程，直接从[配置项目规则和技能](#配置项目规则和技能)开始。

推荐把 Agent 配置分成三层，另外用 Git 排除传输分块和旧状态库。`examples/` 下的模板只供复制，服务不会自动安装这些文件。

| 配置 | 保存位置 | 何时需要 |
|---|---|---|
| 工具接入 | 各客户端的用户配置 | 每个客户端接入一次 `sshlab_mcp`，同一用户共用服务器和项目登记 |
| 项目规则 | 业务项目根目录的 `AGENTS.md` | 每个项目写一份，保留固定目标、目录边界和授权要求 |
| 按需技能 | `.agents/skills/sshlab-mcp/SKILL.md` 或用户级技能目录 | 在巡检、同步、传输、训练和排障时读取，多个项目可共用一份 |

## 1. 接入一个客户端

以下以 Windows 本机连接 Linux 服务器为例。**安装目录**存放服务源码和 `sshlab-mcp.sh`，**业务项目**是你要同步或训练的代码仓库。示例用 `C:/Work/demo` 表示业务项目，`demo` 是项目编号，`lab` 是服务器别名。请换成自己的值。

| 客户端 | 操作 | 如何确认 |
|---|---|---|
| Codex | 按 [README 安装步骤](../README.md#安装)运行到 `scripts/register.py --install`。脚本将入口写入 `~/.codex/config.toml` | 在安装目录运行 `.venv/Scripts/python.exe -IB -X utf8 scripts/verify.py`，看到 `MCP tools: 48`。尚未登记项目时 `Detected: unbound` 正常 |
| Antigravity | 按 [README](../README.md#安装) 准备 Python 环境，运行到 `scripts/verify.py --direct` 即可。在[客户端配置](MCP_CLIENTS.md#antigravity)中合并 `sshlab_mcp` 的 JSON 条目 | 重新加载服务，确认能调用 `project_list` |
| DSH | 按[插件说明](../dsh/sshlab-mcp/README.md)安装，打开侧边栏 **SSH 实验环境** | 等待初始化成功。第 2、3 步直接在页面填写，无需另装源码环境 |
| 其他 stdio 客户端 | 准备相同的 Python 环境，使用[通用配置](MCP_CLIENTS.md#通用-stdio-配置)中的绝对路径 | 重新打开客户端后调用 `project_list` |

同一 Windows 用户下，服务默认读取 `~/.codex/sshlab-mcp/` 里的 `servers.toml` 和 `projects.toml`。设置了 `CODEX_HOME` 时，两个文件都在其下的 `sshlab-mcp/` 目录。切换客户端后，可在本机通过 `config_status` 核对路径和已有登记。已接入的客户端还可用 `client_config` 生成带本机绝对路径的启动参数，供其他客户端使用。不要把返回的完整本机配置贴到公开对话。

## 2. 先登记服务器

使用源码安装时，在**安装目录**打开交互式 Git Bash，先在当前窗口记住脚本位置。`lab` 已存在时跳过 `add`。

```bash
ssh_mcp="$PWD/sshlab-mcp.sh"
bash "$ssh_mcp" add lab
bash "$ssh_mcp" servers
```

按提示输入显示名、主机地址、端口（默认 22）、用户名，再输入两次 SSH 密码（不回显）。服务器别名和项目编号须以小写字母开头，只用小写字母、数字、横线和下划线，最长 32 位。

`add` 成功后密码已保存，运行 `servers` 应能看到 `lab`。已有别名需要更新密码，或用 `server_add` 只登记了连接参数时，运行 `bash "$ssh_mcp" passwd lab`。

DSH 在 **SSH 实验环境** 中添加服务器并设置密码。密码保存在本机 Windows 凭据管理器，不经 MCP 工具传递。可在 `config_status` 中核对 `credential_configured`，它只说明本机是否有凭据。

**首次联网前**，向管理员核对主机指纹。用本机 SSH 客户端以登记的主机和端口连接，确认指纹相符后将密钥保存到当前用户的 `~/.ssh/known_hosts`。遇到密钥变化先暂停并人工核实。

## 3. 再登记业务项目

在同一个 Git Bash 窗口运行。`--local` 明确指定已有的本机目录，`--root` 和 `--python` 填服务器上已有的 Linux 绝对路径。命令只登记本机配置，不创建远端目录。已有项目只运行下方最后一条命令检查映射。

```bash
bash "$ssh_mcp" project-add demo \
  --local "C:/Work/demo" --server lab \
  --root /srv/demo --python /usr/bin/python3 \
  --group src --local-code . --remote-code src
bash "$ssh_mcp" --project demo projects
```

也可以在 DSH 的 **添加项目** 中选择本机目录，填写同一组值并勾选 `lab`。如果希望通过 MCP 登记，调用 `project_add` 时传入下列参数。三种方式任选一种。

```json
{
  "new_project_id": "demo",
  "servers": ["lab"],
  "local_root": "C:/Work/demo",
  "remote_root": "/srv/demo",
  "python": "/usr/bin/python3",
  "primary": "src",
  "local_code": ".",
  "remote_code": "src"
}
```

用 `project_list(project_id="demo")` 或上面的 `projects` 命令确认 `src` 分组的映射为 `. → src`。本机 `C:/Work/demo/train.py` 对应远端 `/srv/demo/src/train.py`。同步时用组内路径 `train.py`，读取和训练时用相对远端根的 `src/train.py`。

新项目默认只有 `READ` 和 `INDEX`。实际权限取服务器、项目和 `targets.<别名>` 的交集。

- **首次登记**时，按需在 `project-add` 命令末尾追加 `--allow SYNC`、`--allow UPLOAD`、`--allow DOWNLOAD` 或 `--allow EXECUTE`。
- **已有项目**要增加同步权限时，先备份 `projects.toml`，在对应项目的 `permissions` 数组中加入 `"SYNC"`，保留其他已授权项。若原来省略了该字段，可在 `[projects.demo]` 下、`[projects.demo.groups]` 之前添加 `permissions = ["READ", "INDEX", "SYNC"]`。重复执行 `project-add` 会被拒绝。详见[多分组与权限](GUIDE.md#多分组与权限)和[项目示例](../examples/projects.example.toml)。

## 4. 分开验证本机登记和远端连接

先在业务项目打开新会话，将下方的 `demo` 和 `lab` 替换为实际值后发送。也可以在终端用 `bash "$ssh_mcp" --project demo doctor --server lab` 检查本机状态库。

> 只查本机。用 project_list 核对 demo 的代码分组，再用 server_list 核对 demo 下 lab 的有效权限。用 workspace_status 查 demo、lab 的 cache，说明上次核实时间。不要连接远端。

应看到 `src` 映射、可选别名 `lab` 和有效权限。`source="cache"` 表示只看本机记录。`checked_at` 为空表示尚无核验记录，`stale=true` 表示缺少近期核验结果。首次索引数为 0 也正常。

确认允许联网后，任选一种方式检查目标。

- 在 **MCP 客户端** 中调用 `workspace_status(project_id="demo", server_id="lab", source="live")`。检查 `source="live"`、`root="/srv/demo"`、`python="/usr/bin/python3"`，主代码目录存在时 `code=true`。再按任务核对磁盘和 GPU。
- 在 **Git Bash** 运行 `bash "$ssh_mcp" --project demo doctor --server lab --live`。确认 `integrity_ok`、`connected`、`workspace_ok` 都为 `true`。
- 在 **DSH** 添加项目后点击 **测试连接**。若多个项目共用服务器，再用上面的客户端调用显式指定项目核对。

到这里就能使用服务。后续的项目规则和技能用于指导 Agent，不会授予新权限，也不会改变客户端加载 MCP 工具的策略。

## 配置项目规则和技能

### 5. 把模板放进业务项目

Codex 和 Antigravity 可以共用下面的项目目录结构。`sshlab_mcp` 是客户端里的服务名，`sshlab-mcp` 是技能名。仅使用 DSH 插件时可直接参考模板中的流程。

```text
demo/
├── AGENTS.md
├── .agents/skills/sshlab-mcp/SKILL.md
└── .gitignore
```

要使用项目级技能，在 **sshlab-mcp 源码安装目录** 的 Git Bash 中，把 `target` 换成业务项目根目录。打算在多个项目间共用技能时，只复制项目规则，技能文件按本节末尾的用户级路径放置。以下命令只复制缺少的模板。已有同名文件时，手动合并需要的段落，保留原规则。使用 DSH 安装包也可直接从本页链接取模板。

```bash
target="C:/Work/demo"
if [ -d "$target" ]; then
  mkdir -p "$target/.agents/skills/sshlab-mcp"
  cp -n examples/AGENTS.example.md "$target/AGENTS.md"
  cp -n examples/sshlab-mcp/SKILL.md "$target/.agents/skills/sshlab-mcp/SKILL.md"
else
  echo "请先核对业务项目目录"
fi
```

编辑业务项目中的 [AGENTS.md 模板](../examples/AGENTS.example.md)，替换所有尖括号占位符，包括终端命令中的项目编号。

| 占位符 | 本例填写 | 在哪里核对 |
|---|---|---|
| `<project_id>` | `demo` | `project_list` 的项目编号 |
| `<server_id>` | `lab` | `server_list(project_id="demo")` 的可用别名 |
| `<remote_root>` | `/srv/demo` | 该服务器的 `remote_root`，对应实时检查的 `root` |
| `<remote_python>` | `/usr/bin/python3` | 该服务器的 `python`，与实际训练解释器一致 |
| `<protected_dir>` | `datasets` | 项目约定的保护目录。无额外限制时删掉对应句子 |

**公开仓库**中只共享脱敏模板。若业务项目尚未跟踪 `AGENTS.md` 且只想在本机使用，可在该项目的 `.git/info/exclude` 中加入 `/AGENTS.md`。若已跟踪此文件，保留通用规则，将私有绑定放在客户端的个人规则中并注明适用的项目，避免跨项目误用。

同一项目有多个目标时，为每个别名列清远端根、解释器和保护范围，优先核对 `targets.<别名>` 的设置。让 Agent 在一项任务里固定使用同一组编号。建议将常驻规则控制在 20 行以内，保留写入边界、凭据保护、覆盖授权和防止重复提交的要求。

[SKILL.md 模板](../examples/sshlab-mcp/SKILL.md) 已包含五个流程及成功判据，保留开头的 `name` 和 `description`，无需填写项目编号。支持按需加载的客户端先看技能名称和说明，匹配任务时才需要正文。接口参数以当前工具签名和[接口手册](API.md)为准。升级后核对这五个流程，避免在规则和技能中重复维护全部工具签名。

**多个项目共用时**，仅合并各项目的 `AGENTS.md`，将技能模板复制到用户级目录即可。Codex 与 Antigravity App、CLI 可共用 `~/.agents/skills/sshlab-mcp/SKILL.md`。独立的 Antigravity IDE 可用 `~/.gemini/config/skills/sshlab-mcp/SKILL.md`。同一客户端尽量只维护一份，避免旧副本继续生效。

### 6. 排除临时文件并验证规则

在业务项目的 `.gitignore` 追加下面的规则，保留分块供续传使用。新项目的状态库默认在用户配置目录的 `sshlab-mcp/state/` 下。仅在使用 `v21_state` 时按真实项目相对路径启用第二条。

```gitignore
.sshlab-mcp-*.part
# /<旧状态目录>/.runtime/
```

若项目原本用 `.agents/` 忽略整个目录，且希望**仅共享此技能**，将原规则替换为以下片段。已有其他共享规则时按需合并。

```gitignore
/.agents/*
!/.agents/skills/
/.agents/skills/*
!/.agents/skills/sshlab-mcp/
/.agents/skills/sshlab-mcp/*
!/.agents/skills/sshlab-mcp/SKILL.md
```

在项目根目录用以下命令检查。第一条应显示匹配分块的规则。准备共享技能时，第二条应列出 `SKILL.md`。

```bash
git check-ignore -v -- .sshlab-mcp-test.part
git ls-files --cached --others --exclude-standard -- .agents/skills/sshlab-mcp/SKILL.md
```

如客户端另有检索排除设置，可同步排除分块和旧状态目录。使用 Antigravity 时，请按当前版本支持的排除设置操作，不要假定创建 `.antigravityignore` 就会生效。Git 忽略规则不会限制远端读写权限，也不会移除已跟踪的文件。

重新打开业务项目并启动新会话，在客户端的技能列表中确认 `sshlab-mcp` 指向刚安装的文件。需要手动选择时，Codex 可用 `$sshlab-mcp`，Antigravity App 和 CLI 可用 `/sshlab-mcp`。发送下面的请求，刻意省略项目编号和别名，检查 Agent 能否根据项目规则选择目标。

> 按本项目的 sshlab-mcp 规则，只用本机缓存告诉我选中了哪个项目、哪台服务器、哪个代码分组，有哪些有效权限，以及上次核实时间。再说明同步一个已有文件前需要哪些步骤。不要联网或执行同步。

本例应返回 `demo`、`lab`、`src` 和有效权限。只读项目应指出还缺 `SYNC`。说明同步步骤时，应提到先实时核实目标、预览、审阅差异及覆盖前取得授权。若开启了调用日志，在安装目录运行 `bash sshlab-mcp.sh calls -n 20`，确认本次只调用了本机查询。首次配置无需上传文件或启动训练。

## 常见问题

| 现象 | 处理办法 |
|---|---|
| 找不到 `project_list` | 核对客户端中的解释器和 `src/launch.py` 绝对路径。按需加载的客户端先搜索或加载该工具，再重开会话 |
| 检测到其他项目，或查询没有分组 | 确认打开的是业务项目。用 `project_list(project_id="demo")` 显式检查映射，并核对各客户端的 `CODEX_HOME` |
| 本机检查通过，联网失败 | 查看 `config_status` 的凭据状态，核对 `known_hosts`、端口和远端路径。`workspace_ok=false` 时重点检查目标的根目录和解释器 |
| 有读取权限却无法预览同步 | `sync_preview` 也要求 `SYNC` 和 `READ`。用带项目编号的 `server_list` 核对有效权限 |
| 读取到的项目规则与预期不符 | 确认会话从业务项目启动，检查是否有同目录的 `AGENTS.override.md` 或子目录规则。参考 [Codex](MCP_CLIENTS.md#codex) 和 [Antigravity](MCP_CLIENTS.md#antigravity) 的检查方法 |
| 工具可用，技能没出现 | 检查目录是否多套一层、文件名是否为 `SKILL.md`、开头的元数据是否完整。客户端不支持技能时可直接按模板中的流程操作 |

**公开分享前**，把真实项目编号、别名、本机用户路径、远端目录和解释器换回占位符。不要提交私有的 `servers.toml`、`projects.toml`、`compatibility.credential_salt`、`logs/call-log.jsonl`、SQLite 状态库或 `rollback/`。
