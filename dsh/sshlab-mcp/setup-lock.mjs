/** Publish a complete lock directory. Never remove a different owner's file. */
import { randomUUID } from 'node:crypto'
import {
  existsSync, mkdirSync, readdirSync, renameSync, rmdirSync, unlinkSync, writeFileSync,
} from 'node:fs'
import path from 'node:path'

function removeOwner(lock, name) {
  try {
    if (name) unlinkSync(path.join(lock, name))
    rmdirSync(lock)
  } catch (error) {
    // Another waiter may have cleared this owner or already acquired the lock.
    if (!['ENOENT', 'ENOTEMPTY', 'EEXIST'].includes(error.code)) throw error
  }
}

function reclaim(lock) {
  let files
  try {
    files = readdirSync(lock)
  } catch (error) {
    if (error.code === 'ENOENT') return
    throw error
  }
  if (!files.length) return removeOwner(lock)
  if (files.length !== 1) return
  const owner = /^([1-9]\d*)-[0-9a-f-]{36}\.json$/.exec(files[0])
  if (!owner) return
  try {
    process.kill(Number(owner[1]), 0)
  } catch (error) {
    // Lack of permission or a reused PID is not evidence of an abandoned lock.
    if (error.code === 'ESRCH') removeOwner(lock, files[0])
  }
}

export function trySetupLock(lock, version) {
  if (existsSync(lock)) {
    reclaim(lock)
    if (existsSync(lock)) return null
  }
  const name = process.pid + '-' + randomUUID() + '.json'
  const staging = lock + '.' + name
  mkdirSync(staging)
  try {
    writeFileSync(path.join(staging, name), JSON.stringify({
      pid: process.pid, version, created: new Date().toISOString(),
    }))
    renameSync(staging, lock)
  } catch (error) {
    removeOwner(staging, name)
    if (['EEXIST', 'ENOTEMPTY', 'EPERM', 'EACCES'].includes(error.code) && existsSync(lock)) return null
    throw error
  }
  return () => removeOwner(lock, name)
}
