window.__ModuleLoader__.load({
  id: 'sshlab-mcp-dsh',
  factory(require) {
    const React = require('react')
    const h = React.createElement
    const NS = 'sshlabMcp'
    const PANEL_ID = 'sshlab-mcp'
    const CSS = [
      '.sshlab-page{box-sizing:border-box;height:100%;min-height:0;overflow-y:auto;padding:calc(16px + var(--dsh-frame-top-clearance,0px)) 24px 32px;color:var(--dsw-alias-label-primary);background:var(--dsw-alias-bg-base)}',
      '.sshlab-inner{max-width:1120px;margin:0 auto;display:flex;flex-direction:column;gap:16px}',
      '.sshlab-head{display:flex;align-items:flex-start;justify-content:space-between;gap:16px;flex-wrap:wrap}',
      '.sshlab-title{font-size:20px;font-weight:600;line-height:28px;margin:0}',
      '.sshlab-sub{color:var(--dsw-alias-label-secondary);font-size:12px;line-height:18px;margin:4px 0 0}',
      '.sshlab-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}',
      '.sshlab-btn{appearance:none;box-sizing:border-box;border:.5px solid transparent;box-shadow:inset 0 0 0 var(--dsh-hairline-width,.5px) var(--dsh-button-outline-color,var(--dsw-alias-border-l3));background:transparent;color:var(--dsw-alias-label-primary);font:inherit;font-size:12px;line-height:18px;border-radius:var(--dsw-radius-sm,6px);height:28px;padding:0 10px;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:4px;color-scheme:inherit}',
      '.sshlab-btn:hover:not(:disabled){background:var(--dsw-alias-interactive-bg-hover)}',
      '.sshlab-btn:active:not(:disabled){background:var(--dsw-alias-interactive-bg-active)}',
      '.sshlab-btn:disabled{opacity:.4;cursor:not-allowed}',
      '.sshlab-primary{background:var(--dsw-alias-button-primary-fill);border-color:transparent;box-shadow:none;color:var(--dsw-alias-label-primary-foreground)}',
      '.sshlab-primary:hover:not(:disabled){background:var(--dsw-alias-button-primary-hover)}',
      '.sshlab-card{border:1px solid var(--dsw-alias-border-l1);border-radius:10px;background:var(--dsw-alias-bg-layer-1,var(--dsw-alias-bg-base));padding:14px}',
      '.sshlab-section-title{font-size:14px;font-weight:600;margin:0}',
      '.sshlab-section-head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:10px}',
      '.sshlab-table-wrap{overflow-x:auto;border:1px solid var(--dsw-alias-border-l1);border-radius:8px}',
      '.sshlab-table{border-collapse:collapse;width:100%;font-size:12px;line-height:18px}',
      '.sshlab-table th{text-align:left;font-weight:600;color:var(--dsw-alias-label-secondary);background:var(--dsw-alias-bg-layer-1,var(--dsw-alias-bg-base));padding:7px 10px;white-space:nowrap;border-bottom:1px solid var(--dsw-alias-border-l1)}',
      '.sshlab-table td{padding:7px 10px;border-bottom:1px solid var(--dsw-alias-border-l1);vertical-align:top}',
      '.sshlab-table tr:last-child td{border-bottom:none}',
      '.sshlab-mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;word-break:break-all}',
      '.sshlab-dim{color:var(--dsw-alias-label-secondary)}',
      '.sshlab-tag{display:inline-block;border:1px solid var(--dsw-alias-border-l2);border-radius:999px;padding:0 7px;font-size:11px;line-height:18px;white-space:nowrap}',
      '.sshlab-tag-ok{color:var(--dsw-alias-state-success-primary);border-color:var(--dsw-alias-state-success-primary)}',
      '.sshlab-tag-warn{color:var(--dsw-alias-state-warning-primary);border-color:var(--dsw-alias-state-warning-primary)}',
      '.sshlab-error,.sshlab-notice{border-radius:8px;padding:8px 12px;font-size:12px;line-height:18px;word-break:break-word}',
      '.sshlab-error{color:var(--dsw-alias-state-error-primary);border:1px solid var(--dsw-alias-state-error-primary);background:var(--dsw-alias-bg-layer-1,var(--dsw-alias-bg-base))}',
      '.sshlab-notice{color:var(--dsw-alias-state-success-primary);border:1px solid var(--dsw-alias-state-success-primary)}',
      '.sshlab-form{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px;margin-top:12px}',
      '.sshlab-field{display:flex;flex-direction:column;gap:4px;font-size:12px}',
      '.sshlab-field label{color:var(--dsw-alias-label-secondary)}',
      '.sshlab-input{box-sizing:border-box;width:100%;height:30px;border:1px solid var(--dsw-alias-border-l2);border-radius:var(--dsw-radius-sm,6px);background:var(--dsw-alias-bg-base);color:var(--dsw-alias-label-primary);font:inherit;font-size:12px;padding:0 8px;outline:none;color-scheme:inherit}',
      '.sshlab-input:focus{border-color:var(--dsw-alias-border-l3)}',
      '.sshlab-input[readonly]{opacity:.7}',
      '.sshlab-select{height:30px}',
      '.sshlab-input-row{display:flex;align-items:center;gap:6px}',
      '.sshlab-input-row .sshlab-input{flex:1;min-width:0}',
      '.sshlab-wide{grid-column:1/-1}',
      '.sshlab-perms{display:flex;flex-wrap:wrap;gap:10px;font-size:12px}',
      '.sshlab-check{display:inline-flex;align-items:center;gap:4px;cursor:pointer}',
      '.sshlab-actions{display:flex;flex-direction:column;gap:4px;align-items:flex-start}',
      '.sshlab-meta{font-size:12px;line-height:19px;color:var(--dsw-alias-label-secondary);display:flex;flex-direction:column;gap:3px}',
      '.sshlab-hint{font-size:11px;line-height:17px;color:var(--dsw-alias-label-secondary)}',
      '.sshlab-setting{display:flex;flex-direction:column;gap:2px;margin-top:4px;padding-top:8px;border-top:1px solid var(--dsw-alias-border-l1)}',
      '.sshlab-empty{padding:16px;color:var(--dsw-alias-label-secondary);font-size:12px}',
      '.sshlab-pwbar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:10px;padding:8px 10px;border:1px dashed var(--dsw-alias-border-l2);border-radius:8px;font-size:12px}',
    ].join('\n')
    const DICT = {
      zh: {
        panel: 'SSH 实验环境', title: 'SSH 实验环境', subtitle: '在本机配置 sshlab-mcp 的服务器与项目；SSH 密码只在本机保存。',
        refresh: '刷新', loading: '正在读取配置…', working: '正在处理…',
        starting: '正在检查运行环境…', waiting: '正在等待另一个安装进程…',
        findingPython: '正在查找 Python 3.11 或更高版本…', venv: '正在创建 Python 环境…',
        dependencies: '正在安装运行依赖，首次安装可能需要几分钟…', verifying: '正在检查 MCP 工具…',
        retry: '重试', setupFailed: '初始化失败。请检查安装文件、Python 3.11 和网络连接后重试。',
        servers: '服务器', projects: '项目', addServer: '添加服务器', addProject: '添加项目',
        alias: '别名', name: '名称', host: '主机', port: '端口', username: '用户名', password: 'SSH 密码',
        permissions: '权限', credential: '凭据', configured: '已配置', notConfigured: '未配置', unknown: '未知',
        default: '默认', yes: '是', no: '否', actions: '操作', setPassword: '设置密码', test: '测试连接',
        setDefault: '设为默认', savePassword: '保存密码', cancel: '取消', submit: '保存', close: '关闭',
        serverAdded: '服务器已添加。', projectAdded: '项目已添加。', passwordSaved: '密码已更新。',
        defaultSwitched: '默认服务器已切换。', testOk: '连接成功', testFailed: '连接失败',
        optionalPassword: 'SSH 密码（可留空，稍后在本机终端录入）', passwordHint: '密码不会显示，也不会写入 DSH 日志或配置文件。',
        passwordPlaceholder: '输入 SSH 密码',
        localRoot: '本机目录', remoteRoot: '远端根目录', python: '远端 Python 路径', serversLabel: '允许的服务器',
        primary: '主代码分组', localCode: '本机代码相对目录', remoteCode: '远端代码相对目录', datasets: '数据集目录（可选）',
        permissionsHint: '项目权限默认包含 READ 与 INDEX；勾选其它能力才能同步、传输或启动训练。',
        service: '服务入口', configHome: '配置目录', pointer: 'DSH 路径配置', pointerOk: '已配置', pointerMissing: '未配置',
        noServers: '还没有登记服务器。', noProjects: '还没有登记项目。',
        addServerTitle: '添加服务器', addProjectTitle: '添加项目',
        passwordFor: '为服务器设置密码：', needPassword: '请输入密码。',
        projectId: '项目编号', projectIdHint: '小写字母开头，可包含数字、下划线和横线。',
        localRootHint: '本机已有的项目目录绝对路径。', remoteRootHint: '远端已存在的绝对路径，例如 /srv/project。',
        pythonHint: '远端 Linux 上已有的 Python 解释器绝对路径。',
        serversAll: '全部', permsHint: '权限来自项目与服务器设置的交集。',
        testSummary: '连接成功', gpu: 'GPU', operationFailed: '操作失败', done: '完成',
        edit: '编辑', editServerTitle: '编辑服务器', saveChanges: '保存修改', serverUpdated: '服务器配置已更新。',
        passwordKeep: 'SSH 密码（留空保持不变）', chooseFolder: '选择文件夹',
        sshImport: '从 ~/.ssh/config 导入', sshImportPlaceholder: '选择 SSH 配置中的主机…',
        noSshConfig: '未发现可导入的 ~/.ssh/config 主机。',
        sshImportHint: '只导入 Host、HostName、User 和 Port；密码仍需单独填写。',
        pointerHint: '首次加载会自动初始化；若长时间未完成，请检查 Python 3.11+ 和网络后重新加载 DSH。',
        logTerminal: 'MCP 日志终端', logTerminalHint: '默认关闭。仅在 DSH 的 PTC（run_code）模式下，每个会话首次调用 sshlab-mcp 工具时会在侧边栏自动打开实时 MCP 调用日志终端；标准模式不会自动打开，关闭终端后同一会话也不会再次自动打开。', logTerminalSaved: 'MCP 日志终端设置已保存。', ptcHint: '推荐在 DeepSeek Harness 的 PTC 模式（run_code）下使用 sshlab-mcp 工具。',
      },
      en: {
        panel: 'SSH lab', title: 'SSH lab environment', subtitle: 'Configure sshlab-mcp servers and projects locally. SSH passwords stay on this computer.',
        refresh: 'Refresh', loading: 'Loading configuration…', working: 'Working…',
        starting: 'Checking the runtime…', waiting: 'Waiting for another installer…',
        findingPython: 'Looking for Python 3.11 or later…', venv: 'Creating the Python environment…',
        dependencies: 'Installing dependencies. The first setup can take a few minutes…', verifying: 'Checking MCP tools…',
        retry: 'Retry', setupFailed: 'Setup failed. Check the installation files, Python 3.11 and network access, then retry.',
        servers: 'Servers', projects: 'Projects', addServer: 'Add server', addProject: 'Add project',
        alias: 'Alias', name: 'Name', host: 'Host', port: 'Port', username: 'Username', password: 'SSH password',
        permissions: 'Permissions', credential: 'Credential', configured: 'Configured', notConfigured: 'Not configured', unknown: 'Unknown',
        default: 'Default', yes: 'Yes', no: 'No', actions: 'Actions', setPassword: 'Set password', test: 'Test connection',
        setDefault: 'Set default', savePassword: 'Save password', cancel: 'Cancel', submit: 'Save', close: 'Close',
        serverAdded: 'Server added.', projectAdded: 'Project added.', passwordSaved: 'Password updated.',
        defaultSwitched: 'Default server changed.', testOk: 'Connection succeeded', testFailed: 'Connection failed',
        optionalPassword: 'SSH password (optional; enter it later in a local terminal)', passwordHint: 'The password is never displayed or written to DSH logs or configuration files.',
        passwordPlaceholder: 'Enter SSH password',
        localRoot: 'Local directory', remoteRoot: 'Remote root', python: 'Remote Python path', serversLabel: 'Allowed servers',
        primary: 'Primary group', localCode: 'Local code subdirectory', remoteCode: 'Remote code subdirectory', datasets: 'Dataset directory (optional)',
        permissionsHint: 'Projects start with READ and INDEX; select more capabilities for sync, transfer, or training.',
        service: 'Service entry', configHome: 'Config directory', pointer: 'DSH path pointer', pointerOk: 'Configured', pointerMissing: 'Not configured',
        noServers: 'No servers registered yet.', noProjects: 'No projects registered yet.',
        addServerTitle: 'Add server', addProjectTitle: 'Add project',
        passwordFor: 'Set password for server:', needPassword: 'Enter a password.',
        projectId: 'Project ID', projectIdHint: 'Lowercase letters, digits, underscores, and hyphens.',
        localRootHint: 'Absolute path of an existing local project directory.', remoteRootHint: 'Absolute remote path such as /srv/project.',
        pythonHint: 'Absolute path of an existing Python interpreter on the remote host.',
        serversAll: 'All', permsHint: 'Effective grants are the intersection of project and server permissions.',
        testSummary: 'Connection succeeded', gpu: 'GPU', operationFailed: 'Operation failed', done: 'Done',
        edit: 'Edit', editServerTitle: 'Edit server', saveChanges: 'Save changes', serverUpdated: 'Server configuration updated.',
        passwordKeep: 'SSH password (leave blank to keep current)', chooseFolder: 'Choose folder',
        sshImport: 'Import from ~/.ssh/config', sshImportPlaceholder: 'Select a host from SSH config…',
        noSshConfig: 'No importable hosts found in ~/.ssh/config.',
        sshImportHint: 'Imports only Host, HostName, User, and Port; the password is still entered separately.',
        pointerHint: 'Initialized automatically on first load; if it stalls, check Python 3.11+ and network access, then reload DSH.',
        logTerminal: 'MCP log terminal', logTerminalHint: 'Off by default. Only in DSH PTC (run_code) mode does the first sshlab-mcp tool call in each session open a live MCP call-log terminal in the sidebar; standard mode never opens it, and closing it does not reopen it for that session.', logTerminalSaved: 'MCP log terminal setting saved.', ptcHint: 'Recommended: use sshlab-mcp tools from DeepSeek Harness PTC mode (run_code).',
      },
    }
    async function api(action, payload) {
      const res = await fetch('/sshlab-mcp/api/' + action, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload || {}),
      })
      let data = null
      try { data = await res.json() } catch (e) { /* not JSON */ }
      if (!res.ok) throw new Error((data && data.error) || ('HTTP ' + res.status))
      if (!data || data.ok === false) throw new Error((data && data.error) || 'Request failed')
      return data
    }
    function PanelIcon(props) {
      const size = (props && props.size) || 16
      return h('svg', { width: size, height: size, viewBox: '0 0 16 16', fill: 'none', stroke: 'currentColor', strokeWidth: 1.5, strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': true },
        h('rect', { x: 1.75, y: 2.75, width: 12.5, height: 10.5, rx: 2 }),
        h('path', { d: 'M4.5 6.25 6.25 7.75 4.5 9.25' }),
        h('path', { d: 'M7.5 9.5h3.5' })
      )
    }
    function blankServer(caps) {
      return { alias: '', name: '', host: '', port: '22', username: '', password: '', permissions: (caps || []).slice() }
    }
    function blankProject() {
      return { new_project_id: '', name: '', local_root: '', remote_root: '', python: '', servers: [], permissions: ['READ', 'INDEX'], primary: 'src', local_code: '.', remote_code: 'src', datasets: '' }
    }
    function createPage(t) {
      return function Page() {
        const [data, setData] = React.useState(null)
        const [error, setError] = React.useState('')
        const [notice, setNotice] = React.useState('')
        const [loading, setLoading] = React.useState(true)
        const [working, setWorking] = React.useState('')
        const [showServer, setShowServer] = React.useState(false)
        const [editingAlias, setEditingAlias] = React.useState('')
        const [showProject, setShowProject] = React.useState(false)
        const [serverForm, setServerForm] = React.useState(blankServer([]))
        const [projectForm, setProjectForm] = React.useState(blankProject())
        const [pwAlias, setPwAlias] = React.useState('')
        const [pwValue, setPwValue] = React.useState('')
        const [stage, setStage] = React.useState('starting')
        const poll = React.useRef({ timer: null, generation: 0 })
        function stopPolling() {
          clearTimeout(poll.current.timer)
          poll.current.generation++
        }
        async function load(retry = false) {
          stopPolling()
          const generation = poll.current.generation
          const current = () => generation === poll.current.generation
          setLoading(true)
          setError('')
          try {
            const status = await api(retry === true ? 'runtime_retry' : 'runtime_status')
            if (!current()) return
            if (status.stage === 'failed') {
              const phase = status.failedAt === 'python' ? 'findingPython' : status.failedAt
              throw new Error((phase ? t(phase) + ' ' : '') + t('setupFailed'))
            }
            if (status.stage !== 'ready') {
              setStage(status.stage === 'python' ? 'findingPython' : status.stage)
              poll.current.timer = setTimeout(() => load(), 1000)
              return
            }
            setStage('loading')
            const res = await api('status')
            if (current()) setData(res)
          } catch (e) {
            if (current()) setError((e && e.message) || String(e))
          }
          if (current()) setLoading(false)
        }
        React.useEffect(() => {
          load()
          return stopPolling
        }, [])
        async function run(action, payload, okText) {
          setWorking(action); setError(''); setNotice('')
          try {
            const res = await api(action, payload)
            setNotice(okText || t('done'))
            await load()
            return res
          } catch (e) {
            setError((e && e.message) || String(e))
            return null
          } finally { setWorking('') }
        }
        function capabilities() { return (data && data.capabilities) || [] }
        function toggle(list, value) {
          return list.includes(value) ? list.filter((x) => x !== value) : list.concat([value])
        }
        function setServerField(field, value) { setServerForm((old) => Object.assign({}, old, { [field]: value })) }
        function setProjectField(field, value) { setProjectForm((old) => Object.assign({}, old, { [field]: value })) }
        function openServerForm() {
          setEditingAlias('')
          setServerForm(blankServer(capabilities()))
          setShowServer(true)
        }
        function editServer(row) {
          setEditingAlias(row.server_id)
          setServerForm({
            alias: row.server_id, name: row.name || '', host: row.host || '',
            port: String(row.port || 22), username: row.username || '', password: '',
            permissions: (row.permissions || []).slice(),
          })
          setPwAlias('')
          setPwValue('')
          setShowServer(true)
        }
        async function pickFolder() {
          setWorking('pick_folder'); setError(''); setNotice('')
          try {
            const res = await api('pick_folder', {})
            if (res.path) setProjectField('local_root', res.path)
          } catch (e) {
            setError((e && e.message) || String(e))
          } finally { setWorking('') }
        }
        async function submitServer(event) {
          event.preventDefault()
          const editing = Boolean(editingAlias)
          const payload = {
            alias: serverForm.alias.trim(), name: serverForm.name.trim(), host: serverForm.host.trim(),
            port: Number(serverForm.port || 22), username: serverForm.username.trim(),
            permissions: serverForm.permissions,
          }
          const password = serverForm.password
          if (password) payload.password = password
          setServerForm((old) => Object.assign({}, old, { password: '' }))
          const result = await run(
            editing ? 'server_update' : 'server_add',
            payload,
            editing ? t('serverUpdated') : t('serverAdded')
          )
          if (result) {
            if (result.hint) setNotice(result.hint)
            setShowServer(false)
            setEditingAlias('')
            setServerForm(blankServer(capabilities()))
          }
        }
        async function submitProject(event) {
          event.preventDefault()
          const payload = {
            new_project_id: projectForm.new_project_id.trim(), name: projectForm.name.trim(),
            local_root: projectForm.local_root.trim(), remote_root: projectForm.remote_root.trim(),
            python: projectForm.python.trim(), servers: projectForm.servers,
            permissions: projectForm.permissions, primary: projectForm.primary.trim() || 'src',
            local_code: projectForm.local_code.trim() || '.', remote_code: projectForm.remote_code.trim() || 'src',
            datasets: projectForm.datasets.trim(),
          }
          const result = await run('project_add', payload, t('projectAdded'))
          if (result) { setShowProject(false); setProjectForm(blankProject()) }
        }
        async function savePassword(event) {
          event.preventDefault()
          const alias = pwAlias
          const value = pwValue
          setPwValue('')
          if (!alias || !value) { setError(t('needPassword')); return }
          const result = await run('server_password', { alias, password: value }, t('passwordSaved'))
          if (result) setPwAlias('')
        }
        async function testAlias(alias) {
          const res = await run('server_test', { alias }, t('testOk'))
          if (res) setNotice(t('testOk') + ': ' + alias + ' · ' + t('gpu') + ' ' + (res.gpu_count || 0))
        }
        async function switchAlias(alias) {
          await run('server_switch', { alias }, t('defaultSwitched'))
        }
        async function setLogTerminalEnabled(enabled) {
          await run('log_terminal_set', { enabled }, t('logTerminalSaved'))
        }
        function permissionBoxes(list, onChange, disabled) {
          return h('div', { className: 'sshlab-perms' }, capabilities().map((cap) =>
            h('label', { key: cap, className: 'sshlab-check' },
              h('input', { type: 'checkbox', checked: list.includes(cap), disabled, onChange: () => onChange(toggle(list, cap)) }),
              cap
            )
          ))
        }
        function field(label, value, onChange, options) {
          const opts = options || {}
          const input = h('input', {
            className: 'sshlab-input', value, onChange: (e) => onChange(e.target.value),
            placeholder: opts.placeholder || '', type: opts.type || 'text',
            autoComplete: opts.autoComplete || 'off',
            disabled: !!working, readOnly: !!opts.disabled,
          })
          const control = opts.action
            ? h('div', { className: 'sshlab-input-row' }, input, opts.action)
            : input
          return h('div', { className: 'sshlab-field' + (opts.wide ? ' sshlab-wide' : '') },
            h('label', null, label),
            control,
            opts.hint ? h('div', { className: 'sshlab-hint' }, opts.hint) : null
          )
        }
        function renderSshImport() {
          const hosts = (data && data.ssh_hosts) || []
          if (!hosts.length) {
            return h('div', { className: 'sshlab-field sshlab-wide' },
              h('label', null, t('sshImport')),
              h('div', { className: 'sshlab-hint' }, t('noSshConfig'))
            )
          }
          return h('div', { className: 'sshlab-field sshlab-wide' },
            h('label', null, t('sshImport')),
            h('select', {
              className: 'sshlab-input sshlab-select', value: '', disabled: !!working,
              onChange: (event) => {
                const item = hosts.find((x) => x.alias === event.target.value)
                if (!item) return
                setServerForm((old) => Object.assign({}, old, {
                  alias: item.alias, name: old.name || item.alias, host: item.host,
                  port: String(item.port || 22), username: item.username || '', password: '',
                }))
              },
            },
              h('option', { value: '' }, t('sshImportPlaceholder')),
              hosts.map((item) => h('option', { key: item.alias, value: item.alias },
                item.alias + '  ·  ' + item.host + (item.username ? '  ·  ' + item.username : '')))
            ),
            h('div', { className: 'sshlab-hint' }, t('sshImportHint'))
          )
        }
        function renderServerForm() {
          if (!showServer) return null
          const editing = Boolean(editingAlias)
          const closeForm = () => {
            setShowServer(false)
            setEditingAlias('')
            setServerForm(blankServer(capabilities()))
          }
          return h('form', { className: 'sshlab-card', onSubmit: submitServer },
            h('div', { className: 'sshlab-section-head' },
              h('h3', { className: 'sshlab-section-title' }, editing ? t('editServerTitle') : t('addServerTitle')),
              h('button', { type: 'button', className: 'sshlab-btn', onClick: closeForm, disabled: !!working }, t('close'))
            ),
            h('div', { className: 'sshlab-form' },
              editing ? null : renderSshImport(),
              field(t('alias'), serverForm.alias, (v) => setServerField('alias', v), { placeholder: 'lab', disabled: editing }),
              field(t('name'), serverForm.name, (v) => setServerField('name', v)),
              field(t('host'), serverForm.host, (v) => setServerField('host', v), { placeholder: 'gpu.example.com' }),
              field(t('port'), serverForm.port, (v) => setServerField('port', v), { placeholder: '22' }),
              field(t('username'), serverForm.username, (v) => setServerField('username', v)),
              field(editing ? t('passwordKeep') : t('optionalPassword'), serverForm.password, (v) => setServerField('password', v), { type: 'password', autoComplete: 'new-password', hint: t('passwordHint') }),
            ),
            h('div', { className: 'sshlab-field sshlab-wide', style: { marginTop: '10px' } }, h('label', null, t('permissions')), permissionBoxes(serverForm.permissions, (v) => setServerField('permissions', v), !!working)),
            h('div', { className: 'sshlab-row', style: { marginTop: '12px' } }, h('button', { type: 'submit', className: 'sshlab-btn sshlab-primary', disabled: !!working }, editing ? t('saveChanges') : t('submit')))
          )
        }
        function renderProjectForm() {
          if (!showProject) return null
          const aliases = ((data && data.servers) || []).map((row) => row.server_id)
          return h('form', { className: 'sshlab-card', onSubmit: submitProject },
            h('div', { className: 'sshlab-section-head' }, h('h3', { className: 'sshlab-section-title' }, t('addProjectTitle')), h('button', { type: 'button', className: 'sshlab-btn', onClick: () => setShowProject(false), disabled: !!working }, t('close'))),
            h('div', { className: 'sshlab-form' },
              field(t('projectId'), projectForm.new_project_id, (v) => setProjectField('new_project_id', v), { placeholder: 'demo', hint: t('projectIdHint') }),
              field(t('name'), projectForm.name, (v) => setProjectField('name', v)),
              field(t('localRoot'), projectForm.local_root, (v) => setProjectField('local_root', v), { placeholder: 'C:/Work/demo', hint: t('localRootHint'), wide: true, action: h('button', { type: 'button', className: 'sshlab-btn', disabled: !!working, onClick: pickFolder }, t('chooseFolder')) }),
              field(t('remoteRoot'), projectForm.remote_root, (v) => setProjectField('remote_root', v), { placeholder: '/srv/demo', hint: t('remoteRootHint') }),
              field(t('python'), projectForm.python, (v) => setProjectField('python', v), { placeholder: '/usr/bin/python3', hint: t('pythonHint') }),
              field(t('datasets'), projectForm.datasets, (v) => setProjectField('datasets', v)),
              field(t('primary'), projectForm.primary, (v) => setProjectField('primary', v)),
              field(t('localCode'), projectForm.local_code, (v) => setProjectField('local_code', v)),
              field(t('remoteCode'), projectForm.remote_code, (v) => setProjectField('remote_code', v)),
            ),
            h('div', { className: 'sshlab-field sshlab-wide', style: { marginTop: '10px' } }, h('label', null, t('serversLabel')),
              aliases.length ? h('div', { className: 'sshlab-perms' }, aliases.map((alias) => h('label', { key: alias, className: 'sshlab-check' },
                h('input', { type: 'checkbox', checked: projectForm.servers.includes(alias), disabled: !!working, onChange: () => setProjectField('servers', toggle(projectForm.servers, alias)) }), alias)))
                : h('div', { className: 'sshlab-hint' }, t('noServers'))),
            h('div', { className: 'sshlab-field sshlab-wide', style: { marginTop: '10px' } }, h('label', null, t('permissions')), permissionBoxes(projectForm.permissions, (v) => setProjectField('permissions', v), !!working), h('div', { className: 'sshlab-hint' }, t('permissionsHint'))),
            h('div', { className: 'sshlab-row', style: { marginTop: '12px' } }, h('button', { type: 'submit', className: 'sshlab-btn sshlab-primary', disabled: !!working }, t('submit')))
          )
        }
        function renderServers() {
          const rows = (data && data.servers) || []
          return h('section', { className: 'sshlab-card' },
            h('div', { className: 'sshlab-section-head' },
              h('h2', { className: 'sshlab-section-title' }, t('servers')),
              h('div', { className: 'sshlab-row' },
                h('button', { type: 'button', className: 'sshlab-btn sshlab-primary', onClick: openServerForm, disabled: !!working }, t('addServer')),
                h('button', { type: 'button', className: 'sshlab-btn', onClick: load, disabled: loading || !!working }, t('refresh'))
              )
            ),
            renderServerForm(),
            pwAlias ? h('form', { className: 'sshlab-pwbar', onSubmit: savePassword },
              h('span', null, t('passwordFor') + ' ' + pwAlias),
              h('input', { className: 'sshlab-input', style: { maxWidth: '240px' }, type: 'password', autoComplete: 'new-password', value: pwValue, placeholder: t('passwordPlaceholder'), onChange: (e) => setPwValue(e.target.value), disabled: !!working }),
              h('button', { type: 'submit', className: 'sshlab-btn sshlab-primary', disabled: !!working }, t('savePassword')),
              h('button', { type: 'button', className: 'sshlab-btn', onClick: () => { setPwAlias(''); setPwValue('') }, disabled: !!working }, t('cancel'))
            ) : null,
            rows.length ? h('div', { className: 'sshlab-table-wrap' }, h('table', { className: 'sshlab-table' },
              h('thead', null, h('tr', null, [t('alias'), t('name'), t('host'), t('port'), t('username'), t('permissions'), t('credential'), t('default'), t('actions')].map((label, i) => h('th', { key: i }, label)))),
              h('tbody', null, rows.map((row) => h('tr', { key: row.server_id },
                h('td', { className: 'sshlab-mono' }, row.server_id),
                h('td', null, row.name),
                h('td', { className: 'sshlab-mono' }, row.host),
                h('td', null, String(row.port)),
                h('td', { className: 'sshlab-mono' }, row.username),
                h('td', null, (row.permissions || []).join(', ')),
                h('td', null, row.credential_configured === true ? h('span', { className: 'sshlab-tag sshlab-tag-ok' }, t('configured')) : row.credential_configured === false ? h('span', { className: 'sshlab-tag sshlab-tag-warn' }, t('notConfigured')) : h('span', { className: 'sshlab-tag' }, t('unknown'))),
                h('td', null, row.active ? h('span', { className: 'sshlab-tag sshlab-tag-ok' }, t('yes')) : t('no')),
                h('td', null, h('div', { className: 'sshlab-actions' },
                  h('button', { type: 'button', className: 'sshlab-btn', disabled: !!working, onClick: () => editServer(row) }, t('edit')),
                  h('button', { type: 'button', className: 'sshlab-btn', disabled: !!working, onClick: () => { setPwAlias(row.server_id); setPwValue('') } }, t('setPassword')),
                  h('button', { type: 'button', className: 'sshlab-btn', disabled: !!working, onClick: () => testAlias(row.server_id) }, t('test')),
                  row.active ? null : h('button', { type: 'button', className: 'sshlab-btn', disabled: !!working, onClick: () => switchAlias(row.server_id) }, t('setDefault'))
                ))
              )))
            )) : h('div', { className: 'sshlab-empty' }, t('noServers'))
          )
        }
        function renderProjects() {
          const rows = (data && data.projects) || []
          return h('section', { className: 'sshlab-card' },
            h('div', { className: 'sshlab-section-head' },
              h('h2', { className: 'sshlab-section-title' }, t('projects')),
              h('button', { type: 'button', className: 'sshlab-btn sshlab-primary', onClick: () => { setProjectForm(blankProject()); setShowProject(true) }, disabled: !!working || loading }, t('addProject'))
            ),
            renderProjectForm(),
            rows.length ? h('div', { className: 'sshlab-table-wrap' }, h('table', { className: 'sshlab-table' },
              h('thead', null, h('tr', null, [t('projectId'), t('name'), t('localRoot'), t('remoteRoot'), t('python'), t('serversLabel'), t('permissions')].map((label, i) => h('th', { key: i }, label)))),
              h('tbody', null, rows.map((row) => h('tr', { key: row.project_id },
                h('td', { className: 'sshlab-mono' }, row.project_id),
                h('td', null, row.name),
                h('td', { className: 'sshlab-mono' }, row.local_root),
                h('td', { className: 'sshlab-mono' }, row.remote_root),
                h('td', { className: 'sshlab-mono' }, row.python),
                h('td', null, (row.servers || []).length ? row.servers.join(', ') : t('serversAll')),
                h('td', null, (row.permissions || []).join(', '))
              )))
            )) : h('div', { className: 'sshlab-empty' }, t('noProjects'))
          )
        }
        const pointer = data && data.dsh_pointer
        return h('div', { className: 'sshlab-page' },
          h('style', null, CSS),
          h('div', { className: 'sshlab-inner' },
            h('div', { className: 'sshlab-head' },
              h('div', null,
                h('h1', { className: 'sshlab-title' }, t('title')),
                h('p', { className: 'sshlab-sub' }, t('subtitle'))
              ),
              working ? h('div', { className: 'sshlab-dim' }, t('working')) : (loading ? h('div', { className: 'sshlab-dim', role: 'status' }, t(stage)) : null)
            ),
            error ? h('div', { className: 'sshlab-error', role: 'alert' }, error) : null,
            notice ? h('div', { className: 'sshlab-notice', role: 'status' }, notice) : null,
            data ? h('div', { className: 'sshlab-card sshlab-meta' },
              h('div', null, h('strong', null, t('service') + ': '), h('span', { className: 'sshlab-mono' }, (data.service && data.service.entry) || '')),
              h('div', null, h('strong', null, t('configHome') + ': '), h('span', { className: 'sshlab-mono' }, (data.paths && (data.paths.config_home || data.paths.servers)) || '')),
              h('div', null, h('strong', null, t('pointer') + ': '), pointer && pointer.exists ? h('span', { className: 'sshlab-tag sshlab-tag-ok' }, t('pointerOk')) : h('span', { className: 'sshlab-tag sshlab-tag-warn' }, t('pointerMissing')), h('span', { className: 'sshlab-dim' }, '  ' + (pointer ? pointer.path : '')),
                pointer && !pointer.exists ? h('div', { className: 'sshlab-hint' }, t('pointerHint')) : null),
              h('div', { className: 'sshlab-setting' },
                h('label', { className: 'sshlab-check' },
                  h('input', {
                    type: 'checkbox',
                    checked: data.mcp_log_terminal === true,
                    disabled: loading || !!working,
                    onChange: (e) => setLogTerminalEnabled(e.target.checked),
                  }),
                  h('strong', null, t('logTerminal'))
                ),
                h('div', { className: 'sshlab-hint' }, t('logTerminalHint')),
                h('div', { className: 'sshlab-hint' }, t('ptcHint'))
              )
            ) : null,
            data && data.warnings && data.warnings.length ? data.warnings.map((warning, i) => h('div', { key: i, className: 'sshlab-error' }, warning)) : null,
            data ? renderServers() : (error && !loading ? h('div', null,
              h('button', { type: 'button', className: 'sshlab-btn sshlab-primary', onClick: () => load(true) }, t('retry'))
            ) : null),
            data ? renderProjects() : null
          )
        )
      }
    }
    return {
      inject: ['slots', 'locale'],
      apply(ctx) {
        ctx.effect(() => ctx.locale.register(NS, DICT), 'sshlab-mcp-dsh: locale')
        const t = ctx.locale.bind(NS)
        ctx.slots.inject('sidebar.panellist', () => ctx.slots.register({
          name: 'sidebar.panellist', id: PANEL_ID, order: 30, label: () => t('panel'), locale: NS,
        }, PanelIcon))
        ctx.slots.inject('main', () => ctx.slots.register({
          name: 'main', key: PANEL_ID,
        }, createPage(t)))
      },
    }
  },
})
