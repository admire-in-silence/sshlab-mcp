/** Host half of the sshlab-mcp bundle: authenticated local config API for the DSH page. */
import { spawn } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { resolveService, runtimeStatus } from './bootstrap.mjs'

export const name = 'sshlab-mcp-dsh'
export const inject = ['webServer']

const ALLOWED = new Set([
  'status',
  'runtime_status',
  'runtime_retry',
  'server_add',
  'server_update',
  'server_password',
  'server_test',
  'server_switch',
  'project_add',
  'pick_folder',
  'log_terminal_set',
])
const MAX_BODY = 64 * 1024
const MAX_OUTPUT = 1024 * 1024
const logTerminalSessions = new Set()
const LOG_TERMINAL_SESSIONS_TTL_MS = 90 * 24 * 60 * 60 * 1000
const LOG_TERMINAL_SESSIONS_LIMIT = 5000

function shellQuote(value) {
  if (process.platform === 'win32') return `'${String(value).replace(/'/g, "''")}'`
  return `'${String(value).replace(/'/g, `'\\''`)}'`
}

function cmdQuote(value) {
  return `"${String(value).replace(/"/g, '""')}"`
}

function isSshlabMcpTool(name) {
  return typeof name === 'string' && name.startsWith('mcp__sshlab_mcp__')
}

function logTerminalStateFile() {
  return path.join(os.homedir(), '.sshlab-mcp', 'log-terminal-sessions.json')
}

function readLogTerminalSessions() {
  try {
    const raw = JSON.parse(readFileSync(logTerminalStateFile(), 'utf8'))
    const source = raw && typeof raw === 'object' && raw.sessions && typeof raw.sessions === 'object'
      ? raw.sessions
      : raw
    const sessions = new Map()
    if (source && typeof source === 'object' && !Array.isArray(source)) {
      for (const [id, time] of Object.entries(source)) {
        if (typeof id === 'string' && id.length > 0 && typeof time === 'number' && Number.isFinite(time)) {
          sessions.set(id, time)
        }
      }
    }
    return sessions
  } catch {
    return new Map()
  }
}

function pruneLogTerminalSessions(sessions, now) {
  const cutoff = now - LOG_TERMINAL_SESSIONS_TTL_MS
  for (const [id, time] of sessions) {
    if (time < cutoff) sessions.delete(id)
  }
  if (sessions.size > LOG_TERMINAL_SESSIONS_LIMIT) {
    const kept = [...sessions].sort((a, b) => b[1] - a[1]).slice(0, LOG_TERMINAL_SESSIONS_LIMIT)
    sessions.clear()
    for (const [id, time] of kept) sessions.set(id, time)
  }
  return sessions
}

function logTerminalSessionServed(id) {
  if (logTerminalSessions.has(id)) return true
  const time = readLogTerminalSessions().get(id)
  if (typeof time !== 'number' || Date.now() - time > LOG_TERMINAL_SESSIONS_TTL_MS) return false
  logTerminalSessions.add(id)
  return true
}

function rememberLogTerminalSession(id) {
  logTerminalSessions.add(id)
  try {
    const now = Date.now()
    const sessions = pruneLogTerminalSessions(readLogTerminalSessions(), now)
    sessions.set(id, now)
    const file = logTerminalStateFile()
    mkdirSync(path.dirname(file), { recursive: true })
    const temporary = `${file}.${process.pid}.${now}.tmp`
    writeFileSync(temporary, JSON.stringify({ sessions: Object.fromEntries(sessions) }, null, 2) + '\n', 'utf8')
    renameSync(temporary, file)
  } catch {
    // The in-memory marker still prevents re-opening in this host process.
  }
}

async function changedWithin(terminal, revision, delayMs, signal) {
  if (terminal.revision > revision) return true
  const wait = new AbortController()
  const end = () => wait.abort()
  const timer = setTimeout(end, Math.max(0, delayMs))
  signal.addEventListener('abort', end, { once: true })
  try {
    await terminal.changed(revision, wait.signal)
    return true
  } catch (error) {
    if (wait.signal.aborted) return false
    throw error
  } finally {
    clearTimeout(timer)
    signal.removeEventListener('abort', end)
  }
}

async function waitForTerminal(terminal, signal) {
  const deadline = Date.now() + 15000
  let revision = terminal.revision
  let lastChange = Date.now()
  let lastProbe = -Infinity
  for (;;) {
    signal.throwIfAborted()
    if (terminal.info.state !== 'running') throw new Error('terminal exited during startup')
    const now = Date.now()
    if (now >= deadline) throw new Error('terminal startup timed out')
    if (now - lastChange >= 300 && now - lastProbe >= 1000) {
      lastProbe = now
      const foreground = await terminal.inspectForeground()
      if (terminal.revision !== revision) {
        revision = terminal.revision
        lastChange = Date.now()
        continue
      }
      if (
        foreground === undefined ||
        foreground.processGroupId === terminal.pid ||
        foreground.inputWaiting
      ) {
        break
      }
    }
    const wake = Math.min(deadline, Math.max(lastChange + 300, lastProbe + 1000))
    if (await changedWithin(terminal, revision, wake - Date.now(), signal)) {
      revision = terminal.revision
      lastChange = Date.now()
    }
  }
  await terminal.drain()
}

async function openLogTerminal(ctx, session) {
  if (!session || typeof session.id !== 'string') return
  if (session.header && session.header.origin === 'subagent') return
  if (logTerminalSessionServed(session.id)) return
  const controller =
    (typeof ctx.get === 'function' ? ctx.get('terminalController') : undefined) ||
    ctx.terminalController
  const sandboxPolicy =
    (typeof ctx.get === 'function' ? ctx.get('sandboxPolicy') : undefined) ||
    ctx.sandboxPolicy
  const agents =
    (typeof ctx.get === 'function' ? ctx.get('agents') : undefined) || ctx.agents
  if (
    !controller ||
    typeof controller.openForAgent !== 'function' ||
    !sandboxPolicy ||
    typeof sandboxPolicy.resolve !== 'function' ||
    !agents ||
    typeof agents.get !== 'function'
  ) {
    return
  }
  const agent = agents.get(session.id)
  if (!agent) return
  logTerminalSessions.add(session.id)
  let terminal
  try {
    const target = await resolveService()
    const cli = path.join(path.dirname(target.entry), 'cli.py')
    if (!existsSync(cli)) {
      logTerminalSessions.delete(session.id)
      return
    }
    const policy = sandboxPolicy.resolve({ session: agent.session })
    const abort = new AbortController()
    const timer = setTimeout(() => abort.abort(), 15000)
    try {
      terminal = await controller.openForAgent(
        agent,
        {
          title: 'sshLab MCP logs',
          cols: 160,
          rows: 40,
          policy,
          preferredShells: process.platform === 'win32' ? ['cmd'] : [],
          env: { PAGER: 'cat', GIT_PAGER: 'cat' },
        },
        abort.signal
      )
      rememberLogTerminalSession(session.id)
      await waitForTerminal(terminal, abort.signal)
    } finally {
      clearTimeout(timer)
    }
    const command =
      process.platform === 'win32'
        ? `${cmdQuote(target.python)} -I -B -X utf8 ${cmdQuote(cli)} calls --follow -n 20`
        : `${shellQuote(target.python)} -I -B -X utf8 ${shellQuote(cli)} calls --follow -n 20`
    await terminal.write(command + '\r')
  } catch {
    // Once the controller created the terminal, the session has been served:
    // the user may have closed it during startup, and it must not re-open.
    if (!terminal) logTerminalSessions.delete(session.id)
  }
}

async function bridge(action, payload) {
  let target
  try {
    target = await resolveService()
  } catch (error) {
    return {
      ok: false,
      error:
        '初始化 sshlab-mcp 运行时失败：' +
        (error && error.message ? error.message : String(error)),
    }
  }
  if (!target || !existsSync(target.bridge)) {
    return {
      ok: false,
      error: '缺少 sshlab-mcp 配置桥 dsh_bridge.py，请更新 sshlab-mcp 服务。',
    }
  }
  return new Promise((resolve) => {
    let settled = false
    let out = ''
    let err = ''
    const finish = (value) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      resolve(value)
    }
    let child
    try {
      child = spawn(target.python, ['-I', '-B', '-X', 'utf8', target.bridge], {
        cwd: path.dirname(target.entry),
        env: process.env,
        stdio: ['pipe', 'pipe', 'pipe'],
        windowsHide: true,
      })
    } catch (error) {
      resolve({ ok: false, error: '无法启动 sshlab-mcp 配置桥。' })
      return
    }
    const timer = setTimeout(() => {
      try { child.kill() } catch {}
      finish({ ok: false, error: '操作超时，请稍后重试。' })
    }, 180000)
    child.stdout.setEncoding('utf8')
    child.stderr.setEncoding('utf8')
    child.stdout.on('data', (chunk) => {
      out += chunk
      if (out.length > MAX_OUTPUT) {
        try { child.kill() } catch {}
        finish({ ok: false, error: '输出过大，操作已中止。' })
      }
    })
    child.stderr.on('data', (chunk) => {
      if (err.length < 8192) err += chunk
    })
    child.on('error', () => finish({ ok: false, error: '无法启动 sshlab-mcp 配置桥。' }))
    child.on('close', (code) => {
      if (settled) return
      try {
        const result = JSON.parse(out)
        if (result && typeof result === 'object') finish(result)
        else finish({ ok: false, error: '配置桥返回了无效结果。' })
      } catch {
        finish({ ok: false, error: code === 0 ? '配置桥返回了无效结果。' : '配置桥执行失败，请检查 sshlab-mcp 安装。' })
      }
    })
    child.stdin.on('error', () => {})
    child.stdin.end(JSON.stringify({ action, ...(payload || {}) }))
  })
}

async function readJson(req) {
  const chunks = []
  let size = 0
  for await (const chunk of req) {
    size += chunk.length
    if (size > MAX_BODY) throw new Error('请求过大。')
    chunks.push(chunk)
  }
  if (!chunks.length) return {}
  const text = Buffer.concat(chunks).toString('utf8')
  if (!text.trim()) return {}
  const data = JSON.parse(text)
  if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('请求格式无效。')
  return data
}

function reply(res, status, data) {
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
  })
  res.end(JSON.stringify(data))
}

async function pickFolder(ctx) {
  const picker =
    (typeof ctx.get === 'function' ? ctx.get('directoryPicker') : undefined) ||
    ctx.directoryPicker
  if (!picker || typeof picker.capability !== 'function') {
    return { ok: false, error: '当前 DSH 没有可用的目录选择器，请手动输入本机路径。' }
  }
  const capability = picker.capability()
  if (!capability || capability.kind !== 'native' || typeof capability.pick !== 'function') {
    return {
      ok: false,
      error: '当前 DSH 使用网页目录浏览而非 Windows 文件夹对话框，请手动输入本机路径。',
    }
  }
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), 300000)
  try {
    const picked = await capability.pick(controller.signal)
    return { ok: true, path: typeof picked === 'string' ? picked : null }
  } catch {
    return { ok: false, error: '打开 Windows 文件夹对话框失败，请手动输入本机路径。' }
  } finally {
    clearTimeout(timer)
  }
}

async function setLogTerminal(ctx, payload) {
  const enabled = payload && payload.enabled
  if (typeof enabled !== 'boolean') {
    return { ok: false, error: 'mcpLogTerminal 必须是布尔值。' }
  }
  const entry = ctx.fiber && ctx.fiber.entry
  const editor = typeof ctx.get === 'function' ? ctx.get('configEditor') : undefined
  if (!entry || !editor || typeof editor.edit !== 'function') {
    return { ok: false, error: '当前 profile 不支持保存插件配置。' }
  }
  try {
    await editor.edit(entry, (current) => ({
      ...(current || {}),
      mcpLogTerminal: enabled,
    }))
    return { ok: true, enabled }
  } catch (error) {
    return {
      ok: false,
      error: '保存 MCP 日志终端设置失败：' + (error && error.message ? error.message : String(error)),
    }
  }
}

export function apply(ctx, config) {
  void resolveService().catch(() => {})
  const logTerminalEnabled = Boolean(config && config.mcpLogTerminal === true)
  if (logTerminalEnabled) {
    ctx.on('session/event', (session, event) => {
      if (!event) return
      // Only PTC mode dispatches count: DSH standard mode calls MCP tools directly
      // with tool/call events and must never auto-open the log terminal.
      if (event.type !== 'tool/ptc-dispatch-start' && event.type !== 'tool/ptc-dispatch') return
      const data = event.data
      if (!data || !isSshlabMcpTool(data.name)) return
      void openLogTerminal(ctx, session)
    }, { global: true })
  }
  const logTerminalStatus = Boolean(config && config.mcpLogTerminal === true)
  const webServer = ctx.get('webServer')
  if (!webServer) return
  ctx.effect(() => webServer.register({
    kind: 'prefix',
    path: '/sshlab-mcp/api',
    handler: async (req, res) => {
      try {
        if (req.method !== 'POST') {
          res.setHeader('Allow', 'POST')
          reply(res, 405, { ok: false, error: 'Method not allowed' })
          return
        }
        const action = new URL(req.url, 'http://localhost').pathname
          .replace(/^\/sshlab-mcp\/api\/?/, '')
          .replace(/\/+$/, '')
        if (!ALLOWED.has(action)) {
          reply(res, 404, { ok: false, error: '未知操作。' })
          return
        }
        let payload
        try { payload = await readJson(req) }
        catch {
          reply(res, 400, { ok: false, error: '请求格式无效。' })
          return
        }
        let result
        if (action === 'runtime_status' || action === 'runtime_retry') {
          if (action === 'runtime_retry' && runtimeStatus().stage === 'failed') {
            void resolveService().catch(() => {})
          }
          result = { ok: true, ...runtimeStatus() }
        } else if (action === 'pick_folder') result = await pickFolder(ctx)
        else if (action === 'log_terminal_set') result = await setLogTerminal(ctx, payload)
        else {
          result = await bridge(action, payload)
          if (action === 'status' && result && typeof result === 'object' && result.ok !== false) {
            result = { ...result, mcp_log_terminal: logTerminalStatus }
          }
        }
        reply(res, 200, result)
      } catch {
        try { reply(res, 500, { ok: false, error: '内部错误。' }) } catch {}
      }
    },
  }))
}
