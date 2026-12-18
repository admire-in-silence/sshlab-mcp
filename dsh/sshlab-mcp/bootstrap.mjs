/**
 * Self-contained runtime bootstrap for the sshlab-mcp DSH plugin.
 * On first use it creates ~/.sshlab-mcp/runtime/<version>/venv from the bundled
 * Python sources and writes ~/.sshlab-mcp/dsh.json. It then acts as a stdio
 * proxy so DSH can start the MCP server without any external repository.
 */
import { spawn } from 'node:child_process'
import {
  closeSync,
  cpSync,
  existsSync,
  mkdirSync,
  openSync,
  readFileSync,
  renameSync,
  rmSync,
  unlinkSync,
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
const PIP_TIMEOUT = 900000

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
    const timer = setTimeout(() => {
      try { child.kill() } catch {}
      finish({ code: -1, stdout, stderr: stderr + '\nTimed out' })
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
      finish({ code: code === null ? -1 : code, stdout, stderr })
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

export async function findSystemPython() {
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
        '-c',
        'import sys, venv, ensurepip; print(sys.version_info[0], sys.version_info[1])',
      ],
      { timeoutMs: 15000 }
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
  const ready = () =>
    existsSync(paths.stamp) &&
    existsSync(paths.python) &&
    existsSync(paths.entry)
  if (ready()) {
    return { python: paths.python, entry: paths.entry, mode: 'bundled' }
  }
  mkdirSync(RUNTIME_ROOT, { recursive: true })
  const deadline = Date.now() + SETUP_TIMEOUT
  let acquired = false
  while (!acquired) {
    if (ready()) {
      return { python: paths.python, entry: paths.entry, mode: 'bundled' }
    }
    try {
      const handle = openSync(paths.lock, 'wx')
      closeSync(handle)
      acquired = true
    } catch (error) {
      if (!error || error.code !== 'EEXIST') throw error
      if (Date.now() > deadline) {
        throw new Error('另一个进程正在准备 sshlab-mcp 运行时，等待超时。')
      }
      await sleep(1000)
    }
  }
  try {
    if (ready()) {
      return { python: paths.python, entry: paths.entry, mode: 'bundled' }
    }
    mkdirSync(paths.directory, { recursive: true })
    rmSync(path.join(paths.directory, 'src'), { recursive: true, force: true })
    cpSync(BUNDLED_SRC, path.join(paths.directory, 'src'), { recursive: true })
    mkdirSync(path.join(paths.directory, 'requirements'), { recursive: true })
    cpSync(
      BUNDLED_REQUIREMENTS,
      path.join(paths.directory, 'requirements', 'requirements-lock.txt')
    )
    rmSync(paths.venv, { recursive: true, force: true })
    const systemPython = await findSystemPython()
    const created = await run(
      systemPython.command,
      [...systemPython.args, '-m', 'venv', paths.venv],
      { timeoutMs: 300000 }
    )
    if (created.code !== 0 || !existsSync(paths.python)) {
      throw new Error(
        '创建 Python 虚拟环境失败：' + tail(created.stderr || created.stdout)
      )
    }
    const installed = await run(
      paths.python,
      [
        '-m',
        'pip',
        'install',
        '--disable-pip-version-check',
        '--no-input',
        '-r',
        path.join(paths.directory, 'requirements', 'requirements-lock.txt'),
      ],
      {
        timeoutMs: PIP_TIMEOUT,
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
    writeFileSync(
      paths.stamp,
      JSON.stringify(
        {
          version: VERSION,
          python: paths.python,
          entry: paths.entry,
          created: new Date().toISOString(),
        },
        null,
        2
      ) + '\n',
      'utf8'
    )
    writePointer(paths.python, paths.entry)
    return { python: paths.python, entry: paths.entry, mode: 'bundled' }
  } finally {
    if (acquired) {
      try { unlinkSync(paths.lock) } catch {}
    }
  }
}

export function ensureRuntime() {
  if (!setupPromise) {
    setupPromise = prepareRuntime().catch((error) => {
      setupPromise = null
      throw error
    })
  }
  return setupPromise
}

export async function resolveService() {
  const envPython = process.env.SSHLAB_MCP_PYTHON
  const envEntry = process.env.SSHLAB_MCP_ENTRY
  if (validTarget(envPython, envEntry)) {
    return {
      python: envPython,
      entry: envEntry,
      bridge: path.join(path.dirname(envEntry), 'dsh_bridge.py'),
      mode: 'env',
    }
  }
  const saved = readPointer()
  const hasBundled = existsSync(BUNDLED_SRC)
  if (saved && validTarget(saved.python, saved.entry)) {
    if (!hasBundled) {
      return {
        python: saved.python,
        entry: saved.entry,
        bridge: path.join(path.dirname(saved.entry), 'dsh_bridge.py'),
        mode: 'pointer',
      }
    }
    if (saved.version === VERSION) {
      return {
        python: saved.python,
        entry: saved.entry,
        bridge: path.join(path.dirname(saved.entry), 'dsh_bridge.py'),
        mode: 'bundled',
      }
    }
  }
  const runtime = await ensureRuntime()
  return {
    ...runtime,
    bridge: path.join(path.dirname(runtime.entry), 'dsh_bridge.py'),
  }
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
    cwd: path.dirname(service.entry),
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
