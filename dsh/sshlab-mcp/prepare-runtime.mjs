import { copyFileSync, cpSync, mkdirSync, rmSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const ROOT = path.resolve(HERE, '..', '..')
const TARGET = path.join(HERE, 'runtime')

rmSync(TARGET, { recursive: true, force: true })
cpSync(path.join(ROOT, 'src'), path.join(TARGET, 'src'), {
  recursive: true,
  filter: (source) =>
    !source.includes(`${path.sep}__pycache__`) &&
    !source.endsWith('.pyc') &&
    !source.endsWith('.pyo'),
})
mkdirSync(path.join(TARGET, 'requirements'), { recursive: true })
copyFileSync(
  path.join(ROOT, 'requirements', 'requirements-lock.txt'),
  path.join(TARGET, 'requirements', 'requirements-lock.txt')
)
process.stdout.write(`Prepared bundled runtime in ${TARGET}\n`)
