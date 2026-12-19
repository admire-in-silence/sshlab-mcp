/** Offline DSH tests. Runtime creation always takes place inside a throwaway home. */
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import {
  copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync,
  rmSync, writeFileSync,
} from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { runInNewContext } from 'node:vm'
import test from 'node:test'
import { trySetupLock } from '../dsh/sshlab-mcp/setup-lock.mjs'
import { findSystemPython, selectPipIndex } from '../dsh/sshlab-mcp/bootstrap.mjs'

const root = fileURLToPath(new URL('../dsh/sshlab-mcp/', import.meta.url))
function temporary(t) {
  const dir = mkdtempSync(path.join(tmpdir(), 'sshlab-dsh-'))
  t.after(() => rmSync(dir, { recursive: true, force: true, maxRetries: 4 }))
  return dir
}

test('a live owner cannot be replaced or release a successor', (t) => {
  const lock = path.join(temporary(t), 'setup.lock')
  const release = trySetupLock(lock, 'test')
  const owner = JSON.parse(readFileSync(path.join(lock, readdirSync(lock)[0])))
  assert.equal(owner.pid, process.pid)
  assert.equal(owner.version, 'test')
  assert.equal(trySetupLock(lock, 'test'), null)
  release()
  const next = trySetupLock(lock, 'test')
  release()
  assert.equal(trySetupLock(lock, 'test'), null)
  next()
  assert.ok(!existsSync(lock))
})

test('another process can recover after the installer exits without cleanup', (t) => {
  const lock = path.join(temporary(t), 'setup.lock')
  execFileSync(process.execPath, ['--input-type=module', '-e',
    "import { trySetupLock } from './setup-lock.mjs'; trySetupLock(process.argv[1], 'test')", lock,
  ], { cwd: root })
  assert.ok(existsSync(lock))
  const release = trySetupLock(lock, 'test')
  assert.equal(typeof release, 'function')
  release()
})

test('Python selection respects the remaining total setup budget', async () => {
  await assert.rejects(findSystemPython(0), /15 分钟/)
})

async function pipResponse(delayMs) {
  const chunks = [[1], [2], [3], [4]]
  const reader = {
    index: 0,
    async read() {
      if (reader.index >= chunks.length) return { done: true, value: undefined }
      if (delayMs > 0) await new Promise(resolve => setTimeout(resolve, delayMs))
      return { done: false, value: new Uint8Array(chunks[reader.index++]) }
    },
    async cancel() {},
  }
  return { ok: true, body: { getReader: () => reader } }
}

test('dependency setup selects the fastest reachable pip index', async () => {
  const fetchWith = delays => async url => pipResponse(delays[new URL(url).hostname])
  const mirror = await selectPipIndex({
    env: {},
    fetch: fetchWith({ 'pypi.org': 60, 'pypi.tuna.tsinghua.edu.cn': 2, 'mirrors.aliyun.com': 80 }),
    maxBytes: 4, timeoutMs: 3000,
  })
  assert.equal(mirror.source, 'mirror')
  assert.equal(mirror.url, 'https://pypi.tuna.tsinghua.edu.cn/simple/')
  const official = await selectPipIndex({
    env: {},
    fetch: fetchWith({ 'pypi.org': 2, 'pypi.tuna.tsinghua.edu.cn': 60, 'mirrors.aliyun.com': 80 }),
    maxBytes: 4, timeoutMs: 3000,
  })
  assert.equal(official.source, 'official')
  assert.equal(official.url, 'https://pypi.org/simple/')
  const fallback = await selectPipIndex({
    env: {},
    fetch: async url => new URL(url).hostname === 'pypi.org' ? pipResponse(2) : { ok: false },
    maxBytes: 4, timeoutMs: 3000,
  })
  assert.equal(fallback.url, 'https://pypi.org/simple/')
  const unreachable = await selectPipIndex({
    env: {}, fetch: async () => { throw new Error('offline') }, maxBytes: 4, timeoutMs: 300,
  })
  assert.equal(unreachable.url, undefined)
  assert.equal(unreachable.source, 'default')
  const explicit = await selectPipIndex({
    env: { SSHLAB_MCP_PIP_INDEX_URL: 'https://mirror.example/simple/' },
    fetch: async () => { throw new Error('must not probe') },
  })
  assert.equal(explicit.url, 'https://mirror.example/simple/')
  assert.equal(explicit.source, 'explicit')
  const configured = await selectPipIndex({
    env: { PIP_INDEX_URL: 'https://mirror.example/simple/' },
    fetch: async () => { throw new Error('must not probe') },
  })
  assert.equal(configured.url, undefined)
  assert.equal(configured.source, 'env')
})

test('host reports progress, retries failed validation and publishes a checked runtime', {
  timeout: 120000,
}, async (t) => {
  const home = temporary(t)
  const pkg = path.join(home, '测试 bundle')
  const src = path.join(pkg, 'runtime', 'src')
  const req = path.join(pkg, 'runtime', 'requirements')
  mkdirSync(src, { recursive: true })
  mkdirSync(req)
  for (const file of ['setup-lock.mjs', 'bootstrap.mjs', 'index.js', 'package.json']) {
    copyFileSync(path.join(root, file), path.join(pkg, file))
  }
  for (const file of ['launch.py', 'dsh_bridge.py']) writeFileSync(path.join(src, file), '')
  writeFileSync(path.join(req, 'requirements-lock.txt'), '')
  const check = path.join(src, 'runtime_check.py')
  writeFileSync(check, 'raise RuntimeError("diagnostic detail")')
  const old = { ...process.env }
  t.after(() => {
    for (const k of Object.keys(process.env)) if (!(k in old)) delete process.env[k]
    Object.assign(process.env, old)
  })
  Object.assign(process.env, {
    HOME: home, USERPROFILE: home, PIP_NO_INDEX: '1', PIP_FIND_LINKS: '',
    SSHLAB_MCP_PYTHON: '', SSHLAB_MCP_ENTRY: '',
    SSHLAB_MCP_SYSTEM_PYTHON: process.env.SSHLAB_MCP_SYSTEM_PYTHON || 'python',
  })
  const { homedir } = await import('node:os')
  assert.equal(path.resolve(homedir()), path.resolve(home))
  const host = await import(pathToFileURL(path.join(pkg, 'index.js')))
  const boot = await import(pathToFileURL(path.join(pkg, 'bootstrap.mjs')))
  const version = JSON.parse(readFileSync(path.join(pkg, 'package.json'))).version
  const runtime = path.join(home, '.sshlab-mcp', 'runtime')
  const stamp = path.join(runtime, version, 'runtime.json')
  const pointer = path.join(home, '.sshlab-mcp', 'dsh.json')
  mkdirSync(runtime, { recursive: true })
  const lock = path.join(runtime, 'setup-' + version + '.lock')
  const release = trySetupLock(lock, version)
  let handler
  host.apply({
    get: () => ({ register: (opts) => { handler = opts.handler } }),
    effect: (fn) => fn(),
  }, {})
  async function request(action) {
    let reply
    await handler({
      method: 'POST', url: '/sshlab-mcp/api/' + action,
      async *[Symbol.asyncIterator]() { yield Buffer.from('{}') },
    }, {
      writeHead: (status) => assert.equal(status, 200),
      end: (body) => { reply = JSON.parse(body) },
    })
    return reply
  }
  assert.equal((await request('runtime_status')).stage, 'waiting')
  release()
  const pending = boot.ensureRuntime()
  assert.equal(pending, boot.ensureRuntime())
  await assert.rejects(pending, /diagnostic detail/)
  assert.deepEqual(await request('runtime_status'), { ok: true, stage: 'failed', failedAt: 'verifying' })
  assert.ok(!existsSync(stamp) && !existsSync(pointer) && !existsSync(lock))
  writeFileSync(check, 'print("ok")')
  assert.equal((await request('runtime_retry')).stage, 'python')
  const installed = await boot.ensureRuntime()
  assert.equal((await request('runtime_status')).stage, 'ready')
  assert.equal(JSON.parse(readFileSync(stamp)).checked, true)
  assert.equal(JSON.parse(readFileSync(pointer)).entry, installed.entry)
  assert.ok(!existsSync(lock))
  rmSync(pointer)
  const fresh = await import(pathToFileURL(path.join(pkg, 'bootstrap.mjs')).href + '?restart')
  assert.equal((await fresh.resolveService()).entry, installed.entry)
  assert.equal(JSON.parse(readFileSync(pointer)).python, installed.python)
})

test('web panel polls during setup, exposes retry and stops when disposed', async () => {
  let page, effect, timer, index, labels
  const state = []
  const actions = []
  const responses = [
    { stage: 'dependencies' }, { stage: 'failed', failedAt: 'dependencies' },
    { stage: 'verifying' }, { stage: 'ready' }, { servers: [], projects: [] },
    { stage: 'waiting' },
  ]
  const react = {
    createElement: (tag, props, ...children) => ({ tag, props, children }),
    useState(initial) {
      const key = index++
      if (!(key in state)) state[key] = initial
      return [state[key], value => { state[key] = value }]
    },
    useRef(initial) { return this.useState({ current: initial })[0] },
    useEffect(fn) { effect = fn },
  }
  const loader = {
    load({ factory }) {
      factory(() => react).apply({
        locale: {
          register: (_, dict) => { labels = dict.zh },
          bind: () => key => labels[key],
        },
        effect: fn => fn(),
        slots: {
          inject: (_, fn) => fn(),
          register: (opts, view) => { if (opts.name === 'main') page = view },
        },
      })
    },
  }
  runInNewContext(readFileSync(path.join(root, 'client.js'), 'utf8'), {
    window: { __ModuleLoader__: loader },
    setTimeout: fn => { timer = fn; return 1 },
    clearTimeout: () => { timer = undefined },
    fetch: async url => {
      actions.push(url.split('/').pop())
      return { ok: true, json: async () => ({ ok: true, ...responses.shift() }) }
    },
  })
  function render() {
    index = 0
    return page()
  }
  function button(node, label) {
    if (!node?.children) return
    if (node.tag === 'button' && node.children.includes(label)) return node
    for (const child of node.children) {
      const match = button(child, label)
      if (match) return match
    }
  }
  render()
  const dispose = effect()
  await new Promise(resolve => setImmediate(resolve))
  assert.ok(JSON.stringify(render()).includes(labels.dependencies))
  await timer()
  const failed = render()
  assert.ok(JSON.stringify(failed).includes(labels.setupFailed))
  assert.equal(timer, undefined)
  await button(failed, labels.retry).props.onClick()
  assert.ok(JSON.stringify(render()).includes(labels.verifying))
  await timer()
  assert.deepEqual(actions, ['runtime_status', 'runtime_status', 'runtime_retry', 'runtime_status', 'status'])
  assert.equal(timer, undefined)
  await button(render(), labels.refresh).props.onClick()
  assert.equal(typeof timer, 'function')
  dispose()
  assert.equal(timer, undefined)
})

test('log terminal opens once per session and never re-opens after the user closes it', {
  timeout: 20000,
}, async (t) => {
  const home = temporary(t)
  const old = { ...process.env }
  t.after(() => {
    for (const key of Object.keys(process.env)) if (!(key in old)) delete process.env[key]
    Object.assign(process.env, old)
  })
  const service = path.join(home, 'service')
  mkdirSync(service, { recursive: true })
  const entry = path.join(service, 'launch.py')
  const cli = path.join(service, 'cli.py')
  const python = path.join(home, process.platform === 'win32' ? 'python.exe' : 'python')
  writeFileSync(entry, '')
  writeFileSync(cli, '')
  writeFileSync(python, '')
  Object.assign(process.env, {
    HOME: home, USERPROFILE: home, SSHLAB_MCP_PYTHON: python, SSHLAB_MCP_ENTRY: entry,
  })
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms))
  function harness(behavior) {
    const state = { opened: 0, writes: [], terminals: [] }
    let listener
    const controller = {
      async openForAgent() {
        state.opened++
        let running = true
        const index = state.opened
        const terminal = {
          id: 'terminal-' + index,
          pid: 5000 + index,
          get info() { return { state: running ? 'running' : 'exited' } },
          revision: 0,
          changed(after, signal) {
            return new Promise((_, reject) => {
              const abort = () => {
                signal.removeEventListener('abort', abort)
                reject(signal.reason || new Error('aborted'))
              }
              if (signal.aborted) abort()
              else signal.addEventListener('abort', abort, { once: true })
            })
          },
          async inspectForeground() { return { processGroupId: 5000 + index, inputWaiting: false } },
          async drain() {},
          async write(data) {
            if (!running) throw new Error('terminal exited')
            state.writes.push(data)
          },
          close() { running = false },
        }
        state.terminals.push(terminal)
        behavior?.(index, terminal)
        return terminal
      },
    }
    const ctx = {
      on(name, callback) { if (name === 'session/event') listener = callback; return () => {} },
      get(name) {
        if (name === 'terminalController') return controller
        if (name === 'sandboxPolicy') return { resolve: () => ({ mode: 'workspace-write' }) }
        if (name === 'agents') return { get: id => id.startsWith('session-') ? { id, session: { id } } : undefined }
        return undefined
      },
      effect(fn) { return fn() },
      fiber: {},
    }
    return {
      state, ctx,
      emit(sessionId, type = 'tool/ptc-dispatch-start') {
        listener({ id: sessionId, header: {} }, { type, data: { name: 'mcp__sshlab_mcp__load_tools' } })
      },
    }
  }
  const url = pathToFileURL(path.join(root, 'index.js')).href
  const host = await import(url + '?log-terminal=' + Date.now())
  const closing = harness((index, terminal) => { setTimeout(() => terminal.close(), 20) })
  host.apply(closing.ctx, { mcpLogTerminal: true })
  closing.emit('session-standard-mode', 'tool/call')
  await delay(60)
  assert.equal(closing.state.opened, 0)
  closing.emit('session-startup-close')
  await delay(420)
  assert.equal(closing.state.opened, 1)
  closing.emit('session-startup-close')
  await delay(60)
  assert.equal(closing.state.opened, 1)
  const live = harness()
  host.apply(live.ctx, { mcpLogTerminal: true })
  live.emit('session-live')
  await delay(450)
  assert.equal(live.state.opened, 1)
  assert.equal(live.state.writes.length, 1)
  assert.match(live.state.writes[0], /cli\.py.*calls --follow -n 20/)
  live.state.terminals[0].close()
  live.emit('session-live')
  await delay(60)
  assert.equal(live.state.opened, 1)
  const restarted = harness()
  const fresh = await import(url + '?log-terminal=' + (Date.now() + 1))
  fresh.apply(restarted.ctx, { mcpLogTerminal: true })
  restarted.emit('session-startup-close')
  await delay(80)
  assert.equal(restarted.state.opened, 0)
})
