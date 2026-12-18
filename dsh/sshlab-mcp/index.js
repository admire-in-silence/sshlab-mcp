/** Host half of the sshlab-mcp bundle: authenticated local config API for the DSH page. */
import { spawn } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { homedir } from 'node:os'
import path from 'node:path'

export const name = 'sshlab-mcp-dsh'
export const inject = ['webServer']

const ALLOWED = new Set([
  'status',
  'server_add',
  'server_update',
  'server_password',
  'server_test',
  'server_switch',
  'project_add',
  'pick_folder',
])
const MAX_BODY = 64 * 1024
const MAX_OUTPUT = 1024 * 1024

function locate() {
  let python = process.env.SSHLAB_MCP_PYTHON || ''
  let entry = process.env.SSHLAB_MCP_ENTRY || ''
  if (!python || !entry) {
    try {
      const saved = JSON.parse(readFileSync(path.join(homedir(), '.sshlab-mcp', 'dsh.json'), 'utf8'))
      if (!python && typeof saved.python === 'string') python = saved.python
      if (!entry && typeof saved.entry === 'string') entry = saved.entry
    } catch { /* report not-configured below */ }
  }
  if (!python || !entry) return null
  return { python, entry, bridge: path.join(path.dirname(entry), 'dsh_bridge.py') }
}

function bridge(action, payload) {
  const target = locate()
  if (!target) {
    return Promise.resolve({
      ok: false,
      error: '尚未配置 sshlab-mcp 路径。请先在本机仓库运行 python scripts/register_dsh.py --config-only。',
    })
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

export function apply(ctx) {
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
        const result =
          action === 'pick_folder' ? await pickFolder(ctx) : await bridge(action, payload)
        reply(res, 200, result)
      } catch {
        try { reply(res, 500, { ok: false, error: '内部错误。' }) } catch {}
      }
    },
  }))
}
