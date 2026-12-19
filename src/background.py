"""Two on-demand, local queue consumers. Each exits when its queue is empty."""

import hashlib
import os
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import profiles
import projects
import transfers
import watch
from ledger import for_profile, request
from transport import Workspace


def exclusive(db, kind):
    return file_lock(db.folder / (kind + ".lock"))


@contextmanager
def file_lock(path):
    with path.open("a+b") as f:
        if f.tell() == 0:
            f.write(b"\0")
            f.flush()
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def alive(db, kind):
    with exclusive(db, kind) as acquired:
        return not acquired


def _event_name(db, kind):
    key = os.path.normcase(str(db.path.resolve())).encode()
    return r"Local\sshlab-mcp-" + hashlib.sha256(key).hexdigest() + "-" + kind


def wake(db, kind):
    if os.name != "nt":
        return
    try:
        import pywintypes
        import win32event
    except ImportError:
        return
    try:
        handle = win32event.OpenEvent(
            win32event.EVENT_MODIFY_STATE, False, _event_name(db, kind)
        )
        try:
            win32event.SetEvent(handle)
        finally:
            handle.Close()
    except (OSError, pywintypes.error):
        # No active worker, or an older consumer still polling this queue.
        return


@contextmanager
def wake_signal(db, kind):
    """Create the auto-reset event before reading the queue to avoid lost wakeups."""
    if os.name != "nt":
        yield None
        return
    try:
        import pywintypes
        import win32event
    except ImportError:
        yield None
        return
    try:
        handle = win32event.CreateEvent(None, False, False, _event_name(db, kind))
    except (OSError, pywintypes.error):
        yield None
        return
    try:
        yield lambda seconds: win32event.WaitForSingleObject(
            handle, max(1, int(seconds * 1000))
        )
    finally:
        handle.Close()


def ensure(db, kind):
    if not db.pending(kind) and not db.waiting(kind):
        return False
    if alive(db, kind):
        wake(db, kind)
        return True
    if db.profile is None:
        raise profiles.ProfileError("后台队列缺少服务器绑定。")
    profiles.select(db.profile.alias, db.profile.scope)
    exe = Path(sys.executable)
    options = {}
    if os.name == "nt":
        exe = exe.with_name("python.exe")
        options["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        )
    else:
        options["start_new_session"] = True
    # Neither Codex pipes nor session log data are inherited by the child.
    # No secondary shell, console or desktop window. The terminal reads the persistent journal.
    child = subprocess.Popen(
        [
            str(exe),
            "-I",
            "-B",
            "-X",
            "utf8",
            str(Path(__file__).with_name("launch.py")),
            kind,
            db.profile.project.id,
            db.profile.project.version,
            db.profile.alias,
            db.profile.scope,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=Path(__file__).resolve().parent,
        close_fds=True,
        **options,
    )
    deadline = time.monotonic() + 4
    delay = 0.025
    while time.monotonic() < deadline:
        if alive(db, kind) or not (db.pending(kind) or db.waiting(kind)):
            return True
        if child.poll() is not None:
            break
        time.sleep(delay)
        delay = min(0.2, delay * 2)
    return alive(db, kind)


_recovered = set()
_recovery_lock = threading.Lock()
_recovering = set()
_retries = {}
_RECOVERY_ERRORS = (
    OSError,
    ValueError,
    sqlite3.Error,
    profiles.ProfileError,
    projects.ProjectError,
)


def recover_once(project):
    """Retry only failed queues on subsequent live operations in this project."""
    if project != projects.current():
        raise projects.ProjectError("不能恢复其他项目的队列。")
    key = project.version
    with _recovery_lock:
        if key in _recovered:
            return True
        if key in _recovering:
            return False
        completed, failures, deadline = _retries.get(key, (set(), 0, 0))
        if time.monotonic() < deadline:
            return False
        _recovering.add(key)
    success = False
    try:
        success = recover(completed)
        return success
    finally:
        with _recovery_lock:
            _recovering.remove(key)
            if success:
                _retries.pop(key, None)
                _recovered.add(key)
            else:
                delay = min(60, 2 ** min(failures, 6))
                _retries[key] = completed, failures + 1, time.monotonic() + delay


def recover(completed=None):
    import ledger

    if completed is None:
        completed = set()
    try:
        entries = profiles.load()[1]
    except _RECOVERY_ERRORS:
        return False
    success = True
    for profile in entries.values():
        try:
            if not (ledger.directory(profile) / "tasks.sqlite3").is_file():
                continue
        except _RECOVERY_ERRORS:
            success = False
            continue
        with request():
            for kind in ("watch", "transfer"):
                key = (profile.scope, kind)
                if key in completed:
                    continue
                try:
                    db = for_profile(profile)
                    if db.pending(kind):
                        if not alive(db, kind):
                            recover_due(db, kind)
                    elif not db.waiting(kind):
                        completed.add(key)
                        continue
                    # A worker can finish between the initial check and ensure().
                    if ensure(db, kind) is False and (
                        db.pending(kind) or db.waiting(kind)
                    ):
                        success = False
                        continue
                    completed.add(key)
                except _RECOVERY_ERRORS:
                    success = False
    return success


def recover_due(db, kind):
    now = time.time()
    with db.write() as c:
        c.execute(
            "UPDATE work SET due=?,revision=revision+1 WHERE active=1 AND kind=? AND state!='retrying'",
            (now, kind),
        )
        c.execute(
            "UPDATE scheduler_jobs SET due=?,revision=revision+1 WHERE active=1 AND kind=? AND id IN (SELECT id FROM work WHERE state!='retrying')",
            (now, kind),
        )
        c.execute(
            "INSERT INTO recovery_records(kind,ref,created) VALUES(?,?,?)",
            (kind, "resume", now),
        )


def process(db, ssh, row):
    key = row["id"]
    monitor = row["kind"] == "watch"
    try:
        if db.profile:
            profile = profiles.select(db.profile.alias, db.profile.scope)
            if profile.project != db.profile.project:
                raise projects.ProjectError("项目已变更，暂停旧任务。")
            if not monitor:
                profile.require(
                    "UPLOAD" if row["params"].get("direction") == "push" else "DOWNLOAD"
                )
        if monitor:
            if db.profile:
                profile.require("READ")
            watch.check(db, ssh, row)
        else:
            transfers.run(db, ssh, row)
    except transfers.Paused:
        return
    except (profiles.ProfileError, projects.ProjectError):
        ssh.close()
        info = db.get(key)["detail"]
        info["error"] = "请核对项目、服务器、凭据和权限后恢复。"
        db.record(
            key,
            "blocked",
            info,
            revision=row["revision"],
            finish=True,
            event=(
                "blocked-" + str(time.time_ns()),
                "监控已暂停" if monitor else "传输已暂停",
                "本机配置或权限不可用。请核对原任务编号和服务器。",
            ),
        )
    except Exception as exc:  # noqa: BLE001 -- preserve per-task failure, never echo payloads
        ssh.close()
        info = db.get(key)["detail"]
        retry = row["detail"].get("retries", 0) + 1
        transient = isinstance(exc, (RuntimeError, TimeoutError, ConnectionError))
        info["retries"] = retry
        info["error"] = (
            str(exc)[:240]
            if isinstance(exc, (RuntimeError, ValueError))
            else type(exc).__name__
        )
        if monitor:
            retry = row["detail"].get("unconfirmed", retry - 1) + 1
            info["unconfirmed"] = retry
            delay = watch.retry(retry)
            info.update(effective_interval=delay, checked_at=time.time())
            event = (
                (
                    "offline",
                    "暂时无法检查训练",
                    f"任务 {key[:12]} 连续三次未能查询。将继续重试，当前未判定为结束。",
                )
                if retry == 3
                else None
            )
            db.record(
                key,
                "unavailable",
                info,
                delay=delay,
                event=event,
                revision=row["revision"],
            )
        elif transient and retry <= 5:
            db.record(
                key,
                "retrying",
                info,
                delay=5 * 2 ** (retry - 1),
                revision=row["revision"],
            )
        else:
            db.record(
                key,
                "blocked",
                info,
                revision=row["revision"],
                finish=True,
                event=(
                    "blocked-" + str(time.time_ns()),
                    "传输已暂停",
                    "保留已有分块。请用 transfer_status 核对错误后续传。",
                ),
            )


def consume(db, kind, ssh, send=None, *, wait=None):
    while True:
        try:
            if db.profile:
                projects.verify(db.profile.project)
        except projects.ProjectError:
            return
        watch.notify(db, send, kind)
        first = db.rows(kind, active=True, limit=1)
        if not first:
            return
        start = time.time()
        delay = first[0]["due"] - start
        if delay <= 0:
            process(db, ssh, first[0])
            continue
        planned = min(30 if wait else 2, max(0.05, delay))
        (wait or time.sleep)(planned)
        elapsed = time.time() - start
        if kind == "watch" and (elapsed > planned + 10 or elapsed < -5):
            ssh.close()
            recover_due(db, kind)


def main(kind, alias, scope):
    if kind not in {"transfer", "watch"}:
        raise ValueError("Unknown queue")
    profile = profiles.select(alias, scope)
    with request():
        _serve(for_profile(profile), kind, profile)


def _serve(db, kind, profile):
    while True:
        with exclusive(db, kind) as acquired:
            if not acquired:
                return
            ssh = Workspace(profile)
            try:
                with wake_signal(db, kind) as wait:
                    consume(db, kind, ssh, wait=wait)
            finally:
                ssh.close()
        # A producer may have queued work just before we released the lock.
        projects.verify(profile.project)
        if not db.pending(kind) and not db.waiting(kind):
            return
