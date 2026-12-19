/**
 * Self-contained runtime bootstrap for the sshlab-mcp DSH plugin.
 * On first use it creates ~/.sshlab-mcp/runtime/<version>/venv from the bundled
 * Python sources and writes ~/.sshlab-mcp/dsh.json. It then acts as a stdio
 * proxy so DSH can start the MCP server without any external repository.
 */
import { trySetupLock } from './setup-lock.mjs'
import { spawn } from 'node:child_process'
import {
  cpSync,
  existsSync,
  mkdirSync,
  readFileSync,
  renameSync,
  rmSync,
  writeFileSync,
} from 'node:fs'
import { homedir } from 'node:os'
import path from 'node:path'
import process from 'node:process'
import { fileURLToPath } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const VERSION = JSON.parse(
  readFileSync(path.join(HERE, 'package.json'), 'utf8')
).version
const BUNDLED_SRC = path.join(HERE, 'runtime', 'src')
const BUNDLED_REQUIREMENTS = path.join(
  HERE,
  'runtime',
  'requirements',
  'requirements-lock.txt'
)
const HOME = homedir()
const POINTER = path.join(HOME, '.sshlab-mcp', 'dsh.json')
const RUNTIME_ROOT = path.join(HOME, '.sshlab-mcp', 'runtime')
const SETUP_TIMEOUT = 900000
let status = { stage: 'starting' }

export function runtimeStatus() {
  return { ...status }
}

function progress(stage, failedAt) {
  status = failedAt ? { stage, failedAt } : { stage }
}

function remaining(deadline, cap = SETUP_TIMEOUT) {
  const ms = Math.ceil(deadline - performance.now())
  if (ms <= 0) throw new Error('准备 sshlab-mcp 运行时超过 15 分钟，请检查网络后重试。')
  return Math.min(ms, cap)
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function run(command, args, options = {}) {
  return new Promise((resolve) => {
    const timeoutMs = options.timeoutMs || 600000
    let child
    try {
      child = spawn(command, args, {
        cwd: options.cwd,
        env: options.env || process.env,
        stdio: ['ignore', 'pipe', 'pipe'],
        windowsHide: true,
      })
    } catch (error) {
      resolve({ code: -1, stdout: '', stderr: String(error && error.message) })
      return
    }
    let stdout = ''
    let stderr = ''
    let settled = false
    const finish = (result) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      resolve(result)
    }
    let timedOut = false
    const timer = setTimeout(() => {
      timedOut = true
      try { child.kill('SIGKILL') } catch {}
    }, timeoutMs)
    child.stdout.setEncoding('utf8')
    child.stderr.setEncoding('utf8')
    child.stdout.on('data', (chunk) => {
      if (stdout.length < 400000) stdout += chunk
    })
    child.stderr.on('data', (chunk) => {
      if (stderr.length < 400000) stderr += chunk
    })
    child.on('error', (error) => {
      finish({ code: -1, stdout, stderr: String(error && error.message) })
    })
    child.on('close', (code) => {
      finish(timedOut
        ? { code: -1, stdout, stderr: '操作超时，请稍后重试。' }
        : { code: code === null ? -1 : code, stdout, stderr })
    })
  })
}

function tail(text) {
  const value = String(text || '').trim()
  return value.length > 4000 ? value.slice(-4000) : value
}

function validTarget(python, entry) {
  return (
    typeof python === 'string' &&
    python.length > 0 &&
    typeof entry === 'string' &&
    entry.length > 0 &&
    existsSync(python) &&
    existsSync(entry)
  )
}

function readPointer() {
  try {
    const saved = JSON.parse(readFileSync(POINTER, 'utf8'))
    if (saved && typeof saved === 'object') return saved
  } catch { /* missing or invalid pointer */ }
  return null
}

function writePointer(python, entry) {
  const saved = readPointer()
  if (saved?.version === VERSION && saved.bundled && saved.python === python && saved.entry === entry) return
  mkdirSync(path.dirname(POINTER), { recursive: true })
  const temporary = path.join(
    path.dirname(POINTER),
    `.dsh-${process.pid}-${Date.now()}.tmp`
  )
  writeFileSync(
    temporary,
    JSON.stringify(
      { python, entry, version: VERSION, bundled: true },
      null,
      2
    ) + '\n',
    'utf8'
  )
  renameSync(temporary, POINTER)
}

function runtimePaths() {
  const safeVersion = VERSION.replace(/[^0-9A-Za-z._-]/g, '_') || 'current'
  const directory = path.join(RUNTIME_ROOT, safeVersion)
  return {
    directory,
    venv: path.join(directory, 'venv'),
    python:
      process.platform === 'win32'
        ? path.join(directory, 'venv', 'Scripts', 'python.exe')
        : path.join(directory, 'venv', 'bin', 'python'),
    entry: path.join(directory, 'src', 'launch.py'),
    stamp: path.join(directory, 'runtime.json'),
    lock: path.join(RUNTIME_ROOT, `setup-${safeVersion}.lock`),
  }
}

function isDesktopRuntime() {
  return (
    process.env.DSH_PROFILE === 'desktop' ||
    Boolean(process.versions && process.versions.electron)
  )
}

function dshRuntimePythons() {
  const candidates = []
  const roots = []
  if (process.env.DSH_PRIMARY_RUNTIME) {
    roots.push(process.env.DSH_PRIMARY_RUNTIME)
  } else if (isDesktopRuntime()) {
    const dshHome = process.env.DSH_HOME || path.join(HOME, '.dsh')
    roots.push(path.join(dshHome, 'dsh-runtimes', 'dsh-primary-runtime'))
  }
  for (const root of roots) {
    try {
      const manifest = JSON.parse(readFileSync(path.join(root, 'runtime.json'), 'utf8'))
      if (manifest.platform && manifest.platform !== process.platform) continue
      if (manifest.arch && manifest.arch !== process.arch) continue
    } catch {
      continue
    }
    const executable =
      process.platform === 'win32'
        ? path.join(root, 'dependencies', 'python', 'python.exe')
        : path.join(root, 'dependencies', 'python', 'bin', 'python3')
    if (existsSync(executable)) {
      candidates.push({ command: executable, args: [] })
    }
  }
  return candidates
}

/** PyPI official source and mirrors probed before dependency installation. */
export const PIP_INDEX_OFFICIAL = 'https://pypi.org/simple/'
export const PIP_INDEX_MIRRORS = [
  'https://pypi.tuna.tsinghua.edu.cn/simple/',
  'https://mirrors.aliyun.com/pypi/simple/',
]
const PIP_PROBE_TIMEOUT_MS = 4000
const PIP_PROBE_MAX_BYTES = 262144

function pipProbeUrl(base) {
  const normalized = base.endsWith('/') ? base : `${base}/`
  try {
    return new URL('mcp/', normalized).href
  } catch {
    return normalized
  }
}

/** Measure how quickly one pip index answers and streams its package page. */
export async function probePipIndex(url, options = {}) {
  const fetchImpl = options.fetch || globalThis.fetch
  if (typeof fetchImpl !== 'function') return null
  const now = options.now || (() => performance.now())
  const timeoutMs = options.timeoutMs ?? PIP_PROBE_TIMEOUT_MS
  const maxBytes = options.maxBytes ?? PIP_PROBE_MAX_BYTES
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  const started = now()
  try {
    const response = await fetchImpl(url, {
      signal: controller.signal,
      redirect: 'follow',
      headers: { 'User-Agent': 'sshlab-mcp-dsh-setup' },
    })
    if (!response || response.ok !== true) return null
    let bytes = 0
    if (response.body && typeof response.body.getReader === 'function') {
      const reader = response.body.getReader()
      try {
        while (bytes < maxBytes) {
          const { done, value } = await reader.read()
          if (done) break
          if (value && value.byteLength) bytes += value.byteLength
          if (controller.signal.aborted) break
        }
      } finally {
        try { await reader.cancel() } catch { /* stream already closed */ }
      }
    } else if (typeof response.arrayBuffer === 'function') {
      const buffer = await response.arrayBuffer()
      bytes = buffer ? buffer.byteLength : 0
    }
    if (bytes <= 0) return null
    const elapsedMs = Math.max(1, now() - started)
    return { url, bytes, elapsedMs, bytesPerSecond: bytes / elapsedMs }
  } catch {
    return null
  } finally {
    clearTimeout(timer)
  }
}

/** Pick the fastest reachable pip index while honoring explicit configuration. */
export async function selectPipIndex(options = {}) {
  const env = options.env || process.env
  if (typeof env.SSHLAB_MCP_PIP_INDEX_URL === 'string' && env.SSHLAB_MCP_PIP_INDEX_URL.trim()) {
    return { url: env.SSHLAB_MCP_PIP_INDEX_URL.trim(), source: 'explicit' }
  }
  if (typeof env.PIP_INDEX_URL === 'string' && env.PIP_INDEX_URL.trim()) {
    return { url: undefined, source: 'env' }
  }
  const official = env.SSHLAB_MCP_PIP_OFFICIAL || PIP_INDEX_OFFICIAL
  const mirrors = env.SSHLAB_MCP_PIP_MIRRORS
    ? String(env.SSHLAB_MCP_PIP_MIRRORS).split(',').map((item) => item.trim()).filter(Boolean)
    : PIP_INDEX_MIRRORS
  const candidates = [
    { url: official, kind: 'official' },
    ...mirrors.map((url) => ({ url, kind: 'mirror' })),
  ]
  const probes = await Promise.all(candidates.map(async (candidate) => ({
    ...candidate,
    probe: await probePipIndex(pipProbeUrl(candidate.url), options),
  })))
  const reachable = probes.filter((item) => item.probe !== null && item.probe.bytesPerSecond > 0)
  if (reachable.length === 0) return { url: undefined, source: 'default', probes }
  reachable.sort((a, b) => b.probe.bytesPerSecond - a.probe.bytesPerSecond)
  const chosen = reachable[0]
  return { url: chosen.url, source: chosen.kind, bytesPerSecond: chosen.probe.bytesPerSecond, probes }
}

export async function findSystemPython(deadline = performance.now() + SETUP_TIMEOUT) {
  const candidates = []
  if (process.env.SSHLAB_MCP_SYSTEM_PYTHON) {
    candidates.push({ command: process.env.SSHLAB_MCP_SYSTEM_PYTHON, args: [] })
  }
  candidates.push(...dshRuntimePythons())
  if (process.platform === 'win32') {
    candidates.push(
      { command: 'py', args: ['-3.11'] },
      { command: 'python', args: [] },
      { command: 'python3', args: [] }
    )
  } else {
    candidates.push(
      { command: 'python3.11', args: [] },
      { command: 'python3', args: [] },
      { command: 'python', args: [] }
    )
  }
  for (const candidate of candidates) {
    const result = await run(
      candidate.command,
      [
        ...candidate.args,
        '-I', '-B', '-c',
        'import sys, venv, ensurepip; print(sys.version_info[0], sys.version_info[1])',
      ],
      { timeoutMs: remaining(deadline, 15000) }
    )
    if (result.code !== 0) continue
    const parts = result.stdout.trim().split(/\s+/)
    const major = Number(parts[0])
    const minor = Number(parts[1])
    if (major === 3 && minor >= 11) return candidate
  }
  throw new Error(
    '未找到 Python 3.11 或更高版本。请安装 Python 3.11 并确保 py 或 python 在 PATH 中；也可以通过 SSHLAB_MCP_SYSTEM_PYTHON 指定解释器。'
  )
}

let setupPromise = null

async function prepareRuntime() {
  if (!existsSync(BUNDLED_SRC) || !existsSync(path.join(BUNDLED_SRC, 'launch.py'))) {
    throw new Error('npm 包缺少内置 Python 服务文件，请重新安装 sshlab-mcp-dsh。')
  }
  if (!existsSync(BUNDLED_REQUIREMENTS)) {
    throw new Error('npm 包缺少内置依赖清单，请重新安装 sshlab-mcp-dsh。')
  }
  const paths = runtimePaths()
  const ready = () => {
    try {
      const stamp = JSON.parse(readFileSync(paths.stamp, 'utf8'))
      return stamp.version === VERSION && stamp.checked === true &&
        stamp.python === paths.python && stamp.entry === paths.entry &&
        validTarget(paths.python, paths.entry) &&
        existsSync(path.join(paths.directory, 'src', 'dsh_bridge.py'))
    } catch {
      return false
    }
  }
  const service = () => {
    writePointer(paths.python, paths.entry)
    return { python: paths.python, entry: paths.entry, mode: 'bundled' }
  }
  if (ready()) return service()
  mkdirSync(RUNTIME_ROOT, { recursive: true })
  const deadline = performance.now() + SETUP_TIMEOUT
  let release
  while (!(release = trySetupLock(paths.lock, VERSION))) {
    if (ready()) return service()
    progress('waiting')
    await sleep(remaining(deadline, 1000))
  }
  try {
    if (ready()) return service()
    progress('python')
    const systemPython = await findSystemPython(deadline)
    progress('venv')
    rmSync(paths.stamp, { force: true })
    mkdirSync(paths.directory, { recursive: true })
    rmSync(path.join(paths.directory, 'src'), { recursive: true, force: true })
    cpSync(BUNDLED_SRC, path.join(paths.directory, 'src'), { recursive: true })
    mkdirSync(path.join(paths.directory, 'requirements'), { recursive: true })
    cpSync(
      BUNDLED_REQUIREMENTS,
      path.join(paths.directory, 'requirements', 'requirements-lock.txt')
    )
    rmSync(paths.venv, { recursive: true, force: true })
    const created = await run(
      systemPython.command,
      [...systemPython.args, '-I', '-m', 'venv', paths.venv],
      { timeoutMs: remaining(deadline, 300000) }
    )
    if (created.code !== 0 || !existsSync(paths.python)) {
      throw new Error(
        '创建 Python 虚拟环境失败：' + tail(created.stderr || created.stdout)
      )
    }
    progress('dependencies')
    const pipIndex = await selectPipIndex()
    const pipArgs = [
      '-I', '-m',
      'pip',
      'install',
      '--disable-pip-version-check',
      '--no-input',
      ...(pipIndex.url ? ['--index-url', pipIndex.url] : []),
      '-r',
      path.join(paths.directory, 'requirements', 'requirements-lock.txt'),
    ]
    const installed = await run(
      paths.python,
      pipArgs,
      {
        timeoutMs: remaining(deadline),
        env: {
          ...process.env,
          PIP_CACHE_DIR:
            process.env.PIP_CACHE_DIR || path.join(RUNTIME_ROOT, 'pip-cache'),
          PIP_DISABLE_PIP_VERSION_CHECK: '1',
        },
      }
    )
    if (installed.code !== 0) {
      throw new Error(
        '安装 sshlab-mcp Python 依赖失败（首次安装需要联网）：' +
          tail(installed.stderr || installed.stdout)
      )
    }
    progress('verifying')
    const checked = await run(
      paths.python,
      ['-I', '-B', '-X', 'utf8', path.join(paths.directory, 'src', 'runtime_check.py')],
      { timeoutMs: remaining(deadline, 60000) }
    )
    if (checked.code !== 0) {
      throw new Error('验证 sshlab-mcp 运行时失败：' + tail(checked.stderr || checked.stdout))
    }
    const stamp = {
      version: VERSION, checked: true, python: paths.python, entry: paths.entry,
      created: new Date().toISOString(),
    }
    writeFileSync(paths.stamp + '.tmp', JSON.stringify(stamp, null, 2) + '\n', 'utf8')
    renameSync(paths.stamp + '.tmp', paths.stamp)
    return service()
  } finally {
    release()
  }
}

export function ensureRuntime() {
  if (!setupPromise) {
    progress('starting')
    setupPromise = prepareRuntime().then((target) => {
      progress('ready')
      return target
    }).catch((error) => {
      setupPromise = null
      // Keep raw pip diagnostics and local paths out of the web API.
      progress('failed', status.stage)
      throw error
    })
  }
  return setupPromise
}

export async function resolveService() {
  const python = process.env.SSHLAB_MCP_PYTHON
  const entry = process.env.SSHLAB_MCP_ENTRY
  let target
  if (validTarget(python, entry)) {
    target = { python, entry, mode: 'env' }
  } else {
    const saved = readPointer()
    if (!existsSync(BUNDLED_SRC) && saved && validTarget(saved.python, saved.entry)) {
      target = { python: saved.python, entry: saved.entry, mode: 'pointer' }
    } else {
      target = await ensureRuntime()
    }
  }
  progress('ready')
  return { ...target, bridge: path.join(path.dirname(target.entry), 'dsh_bridge.py') }
}

function isMain() {
  if (!process.argv[1]) return false
  const invoked = path.resolve(process.argv[1])
  const self = path.resolve(fileURLToPath(import.meta.url))
  return process.platform === 'win32'
    ? invoked.toLowerCase() === self.toLowerCase()
    : invoked === self
}

async function runProxy() {
  const service = await resolveService()
  const child = spawn(service.python, ['-I', '-B', '-X', 'utf8', service.entry], {
    // projects.START snapshots the caller directory before launch.py changes it.
    cwd: process.cwd(),
    env: process.env,
    stdio: 'inherit',
    windowsHide: true,
  })
  const forward = (signal) => {
    try { child.kill(signal) } catch {}
  }
  process.on('SIGINT', () => forward('SIGINT'))
  process.on('SIGTERM', () => forward('SIGTERM'))
  await new Promise((resolve, reject) => {
    child.on('error', reject)
    child.on('close', (code) => {
      process.exitCode = code === null ? 1 : code
      resolve()
    })
  })
}

async function setupOnly() {
  const service = await resolveService()
  process.stdout.write(`sshlab-mcp runtime ready: ${service.entry}\n`)
}

if (isMain()) {
  const task = process.argv.includes('--setup') ? setupOnly() : runProxy()
  task.catch((error) => {
    process.stderr.write(
      `sshlab-mcp runtime bootstrap failed: ${error && error.message ? error.message : error}\n`
    )
    process.exit(1)
  })
}
