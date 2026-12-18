"""Standard-library Linux worker loaded into memory over SSH."""

import base64
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path

BASE = Path.cwd()
JOBS = "runs/sshlab_mcp"
LIMIT = 2 * 1024**2
JOB_FIELDS = (
    "job_id",
    "server_id",
    "state",
    "gpus",
    "started",
    "ended",
    "returncode",
    "log",
    "warning",
    "experiment_id",
    "submission_id",
    "recovered",
    "monitoring",
    "interval_seconds",
)


def policy():
    if "POLICY" in globals():
        return globals()["POLICY"]
    import projects

    return projects.current().remote_rules()


def in_source(name):
    return any(
        top == "." or name == top or name.startswith(top + "/")
        for top in policy()["sources"]
    )


def restricted(name):
    rules = policy()
    return any(
        base and (name == base or name.startswith(base + "/"))
        for base in (
            *rules["outputs"],
            rules["datasets"],
            rules["uploads"],
            rules["special"],
        )
    ) or any(part.lower() in rules["protected"] for part in Path(name).parts)


def safe(name, source=False):
    p = Path(name)
    if (
        p.is_absolute()
        or not name
        or p.as_posix() != name
        or ":" in name
        or any(ord(c) < 32 for c in name)
        or "\\" in name
        or ".." in p.parts
        or any(x.startswith(".") for x in p.parts)
    ):
        raise ValueError("Expected a relative, non-hidden workspace path")
    if source and (
        not in_source(name)
        or p.suffix.lower() not in policy()["extensions"]
        or restricted(name)
    ):
        raise ValueError("Code files only")
    out = BASE / p
    if out.resolve() != out or out.is_symlink():
        raise ValueError("Symlinks are not supported")
    return out


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_small(path):
    if not path.is_file() or path.resolve() != path or path.stat().st_size > LIMIT:
        raise ValueError("Expected a regular file up to 2 MiB")
    with open(
        path, "rb", opener=lambda p, f: os.open(p, f | getattr(os, "O_NOFOLLOW", 0))
    ) as file:
        before = os.fstat(file.fileno())
        if not os.path.samestat(before, path.lstat()) or path.resolve() != path:
            raise ValueError("File identity changed")
        data = file.read(LIMIT + 1)
        after = path.lstat()
        if (
            len(data) > LIMIT
            or not os.path.samestat(before, after)
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_ctime_ns != after.st_ctime_ns
            or path.resolve() != path
        ):
            raise ValueError("File changed during read")
        return data


def current(path):
    return digest(read_small(path)) if path.exists() else None


def atomic(path, data, expected):
    if len(data) > LIMIT:
        raise ValueError("File too large")
    path.parent.mkdir(exist_ok=True, parents=True)
    if path.resolve() != path:
        raise ValueError("Path changed before writing")
    f = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)  # noqa: SIM115
    tmp = Path(f.name)
    try:
        with f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if path.resolve() != path or tmp.resolve() != tmp or current(path) != expected:
            raise ValueError("Destination changed since preview")
        if expected is None:
            os.link(tmp, path)
        else:
            tmp.chmod(path.stat().st_mode & 0o777)
            os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return current(path)


def tail(path, size):
    with path.open("rb") as f:
        f.seek(max(0, path.stat().st_size - size))
        return f.read(size).decode("utf8", "replace")


def info():
    report = {
        "root": str(BASE),
        "python": sys.executable,
        "free_gib": round(shutil.disk_usage(BASE).free / 1024**3, 1),
        "code": (BASE / policy()["code"]).is_dir(),
        "datasets": bool(
            policy()["datasets"] and (BASE / policy()["datasets"]).is_dir()
        ),
    }
    try:
        p = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,name,memory.used,memory.total,utilization.gpu",
                "--format=csv,noheader",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=12,
            check=True,
        )
        report["gpu"] = p.stdout.splitlines()
    except (OSError, subprocess.SubprocessError) as e:
        report["gpu_error"] = str(e)
    return report


def directory_rows(directory):
    """Yield entries in filesystem order without materializing the directory."""
    with os.scandir(directory) as entries:
        for p in entries:
            if not p.name.startswith("."):
                yield {
                    "name": p.name,
                    "type": "link"
                    if p.is_symlink()
                    else "dir"
                    if p.is_dir(follow_symlinks=False)
                    else "file",
                }


def search_rows(directory, pattern, needle):
    def failure(exc):
        raise exc

    if not directory.is_dir():
        raise ValueError("Directory required")
    rules = policy()
    special = BASE / rules["special"] if rules["special"] else None
    for parent, dirs, files in os.walk(directory, onerror=failure):
        folder = Path(parent)
        safe(folder.relative_to(BASE).as_posix())
        dirs[:] = sorted(
            d
            for d in dirs
            if (
                not restricted((folder / d).relative_to(BASE).as_posix())
                or folder / d == special
            )
            and folder != special
            and not d.startswith(".")
            and not (folder / d).is_symlink()
        )
        for name in sorted(files):
            path = folder / name
            if (
                name.startswith(".")
                or path.is_symlink()
                or not path.is_file()
                or not path.match(pattern)
            ):
                continue
            rel = path.relative_to(BASE).as_posix()
            if (
                special
                and path.is_relative_to(special)
                and (folder != special or path.suffix != ".py")
            ):
                continue
            if not needle:
                yield rel
            elif (
                path.suffix.lower() in rules["extensions"]
                and path.stat().st_size <= LIMIT
            ):
                yield rel, read_small(safe(rel))


# Single-threaded helper. Cache only hash states and line numbers, never file text.
_text_checkpoints = OrderedDict()


class SearchPrefix:
    def __init__(self, key):
        self.digest = hashlib.sha256(json.dumps(key).encode())
        self.seen = 0
        self.position = None

    def text(self, files, needle, cursor, offset):
        resume = _text_checkpoints.get(cursor)
        for rel, data in files:
            # Repeat traversal and safe reads. Skip encoding prior hits only if
            # earlier results, the query, the path and the entire file match.
            identity = (self.digest.digest(), digest(rel.encode()), digest(data))
            start = 0
            if resume and resume[0] == identity and self.seen < offset:
                start = resume[1]
                self.digest = resume[2].copy()
                self.seen = offset
            lines = data.decode("utf8", "replace").splitlines()
            for i in range(start, len(lines)):
                if needle in lines[i]:
                    yield {"path": rel, "line": i + 1, "text": lines[i].rstrip()[:320]}
                    self.position = identity, i + 1

    def remember(self, cursor):
        if self.position:
            _text_checkpoints[cursor] = (*self.position, self.digest.copy())
            _text_checkpoints.move_to_end(cursor)
            if len(_text_checkpoints) > 16:
                _text_checkpoints.popitem(last=False)


def live_page(
    op, path, pattern="", needle="", limit=0, cursor="", detail_level="compact"
):
    """Revalidate the prefix on every page, including after a worker restart."""
    if type(limit) is not int or not 0 <= limit <= 500:
        raise ValueError("limit must be 0..500")
    if op not in ("list", "search") or detail_level not in (
        "compact",
        "detail",
        "full",
    ):
        raise ValueError("Invalid page")
    target = safe(path)
    if not target.is_dir():
        raise ValueError("Directory required")
    before = target.stat()
    stamp = (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_ctime_ns)
    key = [op, path, pattern, needle, stamp]
    prefix = SearchPrefix(key)
    initial = prefix.digest.hexdigest()[:16]
    offset = 0
    if cursor:
        if not re.fullmatch(r"[a-f0-9]{24}\.[0-9]{1,16}", cursor):
            raise ValueError("Invalid cursor")
        expected, n = cursor.split(".")
        offset = int(n)
    count = (
        limit
        or {"compact": 30 if op == "list" else 15, "detail": 50, "full": 500}[
            detail_level
        ]
    )
    cap = {"compact": 2500, "detail": 16000, "full": 64000}[detail_level]
    records = (
        directory_rows(target) if op == "list" else search_rows(target, pattern, needle)
    )
    rows = []
    if op == "search" and needle:
        records = prefix.text(records, needle, cursor, offset)
    more = False
    try:
        for item in records:
            if (
                prefix.seen == offset
                and cursor
                and prefix.digest.hexdigest()[:24] != expected
            ):
                raise ValueError("Results changed. Restart the query.")
            encoded = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
            if prefix.seen >= offset:
                if rows and (len(rows) >= count or len(encoded) + 1 > cap):
                    more = True
                    break
                rows.append(item)
                cap -= len(encoded) + 1
            prefix.digest.update(encoded.encode() + b"\0")
            prefix.seen += 1
    finally:
        records.close()
    after = safe(path).stat()
    if (
        (after.st_dev, after.st_ino, after.st_mtime_ns, after.st_ctime_ns) != stamp
        or prefix.seen < offset
        or (cursor and not rows and prefix.digest.hexdigest()[:24] != expected)
    ):
        raise ValueError("Results changed. Restart the query.")
    result = {
        "entries" if op == "list" else "hits": rows,
        "has_more": more,
        "truncated": more,
        "source": "live",
        "snapshot_version": initial,
    }
    if more:
        result["next_cursor"] = f"{prefix.digest.hexdigest()[:24]}.{prefix.seen}"
        prefix.remember(result["next_cursor"])
    else:
        result["total"] = prefix.seen
    return result


LEGACY_RUNNER = """
import os,signal,subprocess,sys,pathlib,json,time
d=pathlib.Path(sys.argv[1])
child=subprocess.Popen(sys.argv[2:],stdin=subprocess.DEVNULL)
signal.signal(signal.SIGTERM,lambda *_:None)
rc=child.wait()
(d/'exit.tmp').write_text(json.dumps(dict(returncode=rc,ended=time.time())))
os.replace(d/'exit.tmp',d/'exit.json')
"""


# The runner writes its own identity before starting the child. An SSH disconnect
# between Popen and the parent's second job.json write then remains recoverable.
RUNNER = """
import os,signal,subprocess,sys,pathlib,json,time
d=pathlib.Path(sys.argv[1])
if d.resolve()!=d:raise SystemExit(125)
proc=pathlib.Path('/proc/self/stat')
if proc.exists():
    stamp=proc.read_text().rsplit(')',1)[1].split()[19]
    with (d/'runner.tmp').open('x') as f:
        json.dump(dict(pid=os.getpid(),ticks=stamp),f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(d/'runner.tmp',d/'runner.json')
try:
    child=subprocess.Popen(sys.argv[2:],stdin=subprocess.DEVNULL)
    signal.signal(signal.SIGTERM,lambda *_:None)
    rc=child.wait()
except OSError:
    rc=127
if d.resolve()!=d:raise SystemExit(125)
with (d/'exit.tmp').open('x') as f:
    json.dump(dict(returncode=rc,ended=time.time()),f)
    f.flush()
    os.fsync(f.fileno())
os.replace(d/'exit.tmp',d/'exit.json')
"""


def boot_id():
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return None


def ticks(pid):
    stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return None if stat[0] == "Z" else stat[19]


def job_dir(job_id):
    if not re.fullmatch("[0-9a-f]{32}", job_id):
        raise ValueError("Invalid job ID")
    return safe(JOBS + "/" + job_id)


def read_job(job_id, record, receipt):
    meta = json.loads(read_small(record))
    if meta.get("job_id") != job_id:
        raise ValueError("Mismatched job record")
    if (not meta.get("pid") or not meta.get("ticks")) and receipt.is_file():
        runner = json.loads(read_small(receipt))
        meta.update(pid=runner["pid"], ticks=runner["ticks"])
    if "pid" not in meta:
        raise ValueError("Missing runner identity")
    return meta


def finish_job(meta, exit_file):
    done = json.loads(read_small(exit_file))
    if type(done.get("returncode")) is not int:
        raise ValueError("Invalid exit record")
    meta.update({k: done[k] for k in ("ended", "returncode") if k in done})
    meta["state"] = "finished"


def status(job_id, size=0, stop=False, log_cursor=None):
    folder = job_dir(job_id)
    record = safe(f"{JOBS}/{job_id}/job.json")
    if not record.exists() and folder.is_dir():
        return {"job_id": job_id, "state": "unknown"}
    exit_file = safe(f"{JOBS}/{job_id}/exit.json")
    receipt = safe(f"{JOBS}/{job_id}/runner.json")
    meta = read_job(job_id, record, receipt)
    pid = meta["pid"]
    if exit_file.exists():
        finish_job(meta, exit_file)
    else:
        meta["state"] = "unknown"
        try:
            if (
                (not meta.get("boot_id") or meta["boot_id"] == boot_id())
                and type(pid) is int
                and pid > 1
                and ticks(pid)
                and ticks(pid) == meta["ticks"]
                and os.getpgid(pid) == pid
            ):
                cmd = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
                if os.fsencode(folder) not in cmd or not any(
                    code.encode() in cmd for code in (RUNNER, LEGACY_RUNNER)
                ):
                    return meta
                meta["state"] = "running"
                if stop:
                    if ticks(pid) != meta["ticks"] or os.getpgid(pid) != pid:
                        meta["state"] = "unknown"
                        return meta
                    os.killpg(pid, signal.SIGTERM)
                    meta["state"] = "stop_requested"
        except (ProcessLookupError, FileNotFoundError):
            pass
    if size and (folder / "output.log").is_file():
        log = safe(f"{JOBS}/{job_id}/output.log")
        size = min(32768, max(1, size))
        if log_cursor is None:
            meta["tail"] = tail(log, size)
        else:
            with log.open("rb") as stream:
                info = os.fstat(stream.fileno())
                if log.resolve() != log or not os.path.samestat(info, log.lstat()):
                    raise ValueError("Log changed")
                identity = [str(info.st_dev), str(info.st_ino)]
                last = log_cursor.get("offset", 0)
                if (
                    log_cursor.get("identity") != identity
                    or not 0 <= last <= info.st_size
                ):
                    last = 0
                start = max(last, info.st_size - size)
                stream.seek(start)
                data = stream.read(info.st_size - start)
                # Incomplete lines are read again next time when possible.
                if meta["state"] != "finished" and data and not data.endswith(b"\n"):
                    end = data.rfind(b"\n") + 1
                    if end:
                        data = data[:end]
                    elif len(data) < size:
                        data = b""
                text = data.decode("utf8", "replace")
                meta.update(
                    tail=text,
                    log_cursor={"identity": identity, "offset": start + len(data)},
                    log_skipped=start > last,
                )
    return meta


@contextmanager
def submission_lock():
    # Lock the existing job directory on Linux. No persistent process or database.
    root = safe(JOBS)
    root.mkdir(parents=True, exist_ok=True)
    if os.name != "posix":
        yield
        return
    import fcntl

    fd = os.open(safe(JOBS), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        until = time.monotonic() + 15
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    raise TimeoutError("Training registration is busy")
                time.sleep(0.05)
        if not os.path.samestat(os.fstat(fd), safe(JOBS).lstat()):
            raise ValueError("Registration directory changed")
        yield
    finally:
        os.close(fd)


def find_submission(signature):
    if not signature:
        return None
    for folder in safe(JOBS).iterdir():
        if folder.is_symlink() or not re.fullmatch("[0-9a-f]{32}", folder.name):
            continue
        # A verified exit is final. Never infer an exit merely from a missing pid.
        record = safe(f"{JOBS}/{folder.name}/job.json")
        if not record.exists():
            continue
        try:
            meta = json.loads(read_small(record))
        except (ValueError, OSError):
            raise ValueError("Cannot verify a previous training record") from None
        if meta.get("signature") != signature:
            continue
        found = status(folder.name)
        if found["state"] != "finished":
            return dict(found, recovered=True)
    return None


def start_job(
    script,
    args,
    cwd,
    gpus,
    submission_id="",
    expected=None,
    signature="",
    experiment_id="",
    allow_duplicate=False,
):
    if not expected or script not in expected:
        raise ValueError("Verified training snapshot required")
    if submission_id:
        job_dir(submission_id)
    safe(script, True)
    with submission_lock():
        if not allow_duplicate and not (
            submission_id and job_dir(submission_id).exists()
        ):
            prior = find_submission(signature)
            if prior:
                return prior
        return launch_job(
            script, args, cwd, gpus, submission_id, expected, signature, experiment_id
        )


def launch_job(
    script, args, cwd, gpus, submission_id, expected, signature, experiment_id
):
    file = safe(script, True)
    work = safe(cwd)
    if (
        not file.is_file()
        or file.suffix != ".py"
        or not work.is_dir()
        or not in_source(cwd)
        or restricted(cwd)
    ):
        raise ValueError("Check script and code working directory")
    if not re.fullmatch(r"[0-9]+(,[0-9]+)*", gpus):
        raise ValueError("Select explicit GPU indices")
    job_id = submission_id or uuid.uuid4().hex
    folder = job_dir(job_id)
    if folder.exists():
        item = status(job_id)
        if item.get("signature", signature) != signature:
            raise ValueError("Conflicting submission")
        return dict(item, recovered=True)
    for name, sha in (expected or {}).items():
        if digest(read_small(safe(name))) != sha:
            raise ValueError("Training input changed before submission")
    if not expected or script not in expected:
        raise ValueError("Verified training snapshot required")
    try:
        folder.mkdir(parents=True, mode=0o700)
    except FileExistsError:
        return dict(status(job_id), recovered=True)
    if job_dir(job_id) != folder:
        raise ValueError("Job path changed")
    env = dict(os.environ, CUDA_VISIBLE_DEVICES=gpus, PYTHONDONTWRITEBYTECODE="1")
    command = [sys.executable, "-Bu", str(file), *args]
    meta = {
        "job_id": job_id,
        "submission_id": job_id,
        "experiment_id": experiment_id,
        "signature": signature,
        "pid": 0,
        "ticks": None,
        "boot_id": boot_id(),
        "started": time.time(),
        "gpus": gpus,
        "command": command,
        "cwd": cwd,
        "log": str(folder / "output.log"),
    }
    old = atomic(folder / "job.json", json.dumps(meta).encode(), None)
    if (
        safe(script, True) != file
        or safe(cwd) != work
        or digest(read_small(file)) != expected[script]
    ):
        raise ValueError("Training inputs changed")
    with safe(f"{JOBS}/{job_id}/output.log").open("xb") as log:
        process = subprocess.Popen(
            [sys.executable, "-IBu", "-c", RUNNER, str(folder), *command],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=env,
            cwd=work,
            start_new_session=True,
        )
    try:
        identity = ticks(process.pid)
    except (FileNotFoundError, ProcessLookupError):
        identity = None
    meta.update(pid=process.pid, ticks=identity)
    atomic(folder / "job.json", json.dumps(meta).encode(), old)
    return dict(meta, state="running" if identity else "unknown")


# The SSH interpreter processes one request at a time. Linux ctime changes
# even when a writer restores mtime. Other systems use the uncached path.
_HISTORY_SUPPORTED = sys.platform == "linux"
_HISTORY_LIMIT = 2048
_HISTORY_TTL = 60
_history = OrderedDict()


def history_stamp(folder):
    marks = []
    for name in ("job.json", "exit.json", "runner.json"):
        path = folder / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            if name != "runner.json":
                return None
            marks.append(None)
            continue
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size > LIMIT
            or not os.access(path, os.R_OK)
        ):
            return None
        marks.append(
            (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        )
    return tuple(marks)


def history_job(job_id):
    """Only jobs listings may reuse a finished receipt. Never cache controls."""
    if not _HISTORY_SUPPORTED:
        return status(job_id)
    folder = job_dir(job_id)
    before = history_stamp(folder)
    cached = _history.pop(folder, None)
    now = time.monotonic()
    if before and cached and now < cached[0] and before == cached[1]:
        _history[folder] = cached
        return json.loads(cached[2])
    if not before:
        return status(job_id)
    # The directory is verified by job_dir. history_stamp rejects symlinks
    # and read_small independently checks the resolved path and open file.
    job = read_job(job_id, folder / "job.json", folder / "runner.json")
    finish_job(job, folder / "exit.json")
    if history_stamp(job_dir(job_id)) != before:
        return status(job_id)
    if "tail" not in job:
        data = json.dumps(job, separators=(",", ":")).encode()
        if len(data) <= 4096:
            _history[folder] = (now + _HISTORY_TTL, before, data)
            if len(_history) > _HISTORY_LIMIT:
                _history.popitem(last=False)
    return job


def dispatch(op, **q):
    if Path.cwd() != BASE or BASE.resolve() != BASE:
        raise ValueError("Wrong workspace")
    if op == "health":
        return info()
    if op in (
        "scan",
        "confirm",
        "inspect",
        "snapshot",
        "artifacts",
        "slices",
        "tracked",
    ):
        if "_remote_files" in globals():
            return globals()["_remote_files"][op](safe, read_small, **q)
        import remote_files

        return getattr(remote_files, op)(safe, read_small, **q)
    if op in ("list", "search"):
        return live_page(op, **q)
    if op == "read":
        path = safe(q["path"])
        if not path.is_file():
            raise ValueError("Regular file required")
        if q["tail_bytes"]:
            return {"text": tail(path, min(32768, max(q["tail_bytes"], 1)))}
        data = read_small(path)
        lines = data.decode("utf8").splitlines()
        start = max(0, q["line"] - 1)
        return {
            "sha256": digest(data),
            "text": "\n".join(lines[start : start + 200])[:32000],
            "lines": len(lines),
        }
    if op == "hash":
        return {p: current(safe(p, True)) for p in q["paths"]}
    if op == "get":
        data = read_small(safe(q["path"], q.get("source", False)))
        return {"content": base64.b64encode(data).decode(), "sha256": digest(data)}
    if op == "put":
        return atomic(
            safe(q["path"], True),
            base64.b64decode(q["content"], validate=True),
            q["expected"],
        )
    if op == "start":
        return start_job(**q)
    if op == "lookup":
        key = q["job_id"]
        return (
            status(key) if job_dir(key).exists() else {"job_id": key, "state": "absent"}
        )
    if op == "status":
        return status(**q)
    if op == "jobs":
        folder = safe(JOBS)
        if not folder.exists():
            return []
        ids = []
        with os.scandir(folder) as entries:
            for d in entries:
                if not re.fullmatch("[0-9a-f]{32}", d.name) or not d.is_dir(
                    follow_symlinks=False
                ):
                    continue
                try:
                    if (folder / d.name / "job.json").is_file():
                        ids.append((d.name, d.stat(follow_symlinks=False).st_mtime))
                except FileNotFoundError:
                    continue
        ids.sort(key=lambda item: item[1], reverse=True)
        result = []
        for index, (job_id, _) in enumerate(ids):
            try:
                job = history_job(job_id) if index < _HISTORY_LIMIT else status(job_id)
                if q.get("compact"):
                    # Keep log excerpts for the local metrics parser, if present.
                    job = {k: job[k] for k in (*JOB_FIELDS, "tail") if k in job}
                result.append(job)
            except (ValueError, OSError, KeyError, TypeError, AttributeError):
                result.append(
                    {
                        "job_id": job_id,
                        "state": "unknown",
                        "warning": "Unusable task record",
                    }
                )
        return result
    raise ValueError("Unknown operation")
