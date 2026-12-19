"""Local-only MCP call journal and Git Bash viewer. Never print from record()."""

import json
import os
import shutil
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path

import projects
from log_redaction import _MASK, _clean, _private_path

_LOCK = threading.Lock()
_PREFIX = "SSHLAB_MCP_CALL_LOG"
_DISABLED = {"0", "off", "false", "no", "disable"}
_DEFAULT_MAX_BYTES = 30 * 1024 * 1024
_DEFAULT_RETENTION_DAYS = 30
_DEFAULT_CLEANUP_HOURS = 24
_LOCK_WAIT = 1.0
_DEFAULT_LOG_DIR = Path(__file__).resolve().parents[1] / "logs"


def log_path():
    override = os.getenv(_PREFIX + "_PATH")
    if not override:
        return _DEFAULT_LOG_DIR / "call-log.jsonl"
    path = Path(override).expanduser()
    return path if path.is_absolute() else projects.HOME / path


def _env_limit(name, default):
    raw = os.getenv(_PREFIX + name)
    if raw is None:
        return default
    try:
        value = int(raw.strip())
    except (AttributeError, ValueError):
        return default
    if name == "_MAX_BYTES":
        return min(value, _DEFAULT_MAX_BYTES) if value > 0 else default
    if name == "_RETENTION_DAYS":
        return value if value >= 0 else default
    if name == "_CLEANUP_HOURS":
        return value if value > 0 else default
    return default


def _max_bytes():
    return _env_limit("_MAX_BYTES", _DEFAULT_MAX_BYTES)


def _retention_days():
    return _env_limit("_RETENTION_DAYS", _DEFAULT_RETENTION_DAYS)


def _cleanup_hours():
    return _env_limit("_CLEANUP_HOURS", _DEFAULT_CLEANUP_HOURS)


def _marker(path):
    return path.with_name(path.name + ".maintained")


def _lock_path(path):
    return path.with_name(path.name + ".lock")


def _iso_time(now):
    return datetime.fromtimestamp(now).astimezone().isoformat(timespec="milliseconds")


def _timestamp(row):
    value = row.get("ts")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    value = row.get("time")
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                parsed = parsed.astimezone()
            return parsed.timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return None


@contextmanager
def _locked(path):
    """Serialize writers across processes. Closing the handle releases its lock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock_path(path).open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        deadline = time.monotonic() + _LOCK_WAIT
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(0.01)
        yield True


def _due(path, now, hours):
    try:
        last = _marker(path).stat().st_mtime
    except OSError:
        return True
    return now - last >= hours * 3600


def _mark(path, now):
    try:
        marker = _marker(path)
        marker.parent.mkdir(parents=True, exist_ok=True)
        if not marker.exists():
            marker.touch()
        os.utime(marker, (now, now))
    except OSError:
        pass


def _fit_record(row, max_bytes):
    """Serialize one record; shrink large args/result, or skip if even the skeleton is too big."""

    def encode(item):
        return (_json(item) + "\n").encode("utf-8", "backslashreplace")

    data = encode(row)
    if len(data) <= max_bytes:
        return data
    trimmed = dict(row)
    for key in ("args", "result"):
        if key in trimmed:
            value = trimmed[key]
            try:
                text = value if isinstance(value, str) else _json(value)
            except (TypeError, ValueError, RecursionError):
                text = str(value)
            trimmed[key] = text[:1024]
            trimmed[key + "_truncated"] = True
    data = encode(trimmed)
    if len(data) <= max_bytes:
        return data
    for key in ("args", "result"):
        if key in trimmed:
            trimmed[key] = ""
            trimmed[key + "_truncated"] = True
    if isinstance(trimmed.get("error"), str):
        trimmed["error"] = trimmed["error"][:1024]
    data = encode(trimmed)
    return data if len(data) <= max_bytes else None


@contextmanager
def _temporary(path):
    # Keep the original intact until a complete replacement is ready.
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=".calls-", delete=False
    ) as tmp:
        name = Path(tmp.name)
    try:
        yield name
    finally:
        with suppress(FileNotFoundError):
            name.unlink()


def open_reader(path):
    """Keep the viewed snapshot readable while a writer replaces the journal."""
    if os.name != "nt":
        return path.open("rb")
    try:
        import msvcrt

        import pywintypes
        import win32con
        import win32file
    except ImportError:
        return path.open("rb")  # Standard library only CLI installation.
    try:
        handle = win32file.CreateFile(
            str(path),
            win32con.GENERIC_READ,
            win32con.FILE_SHARE_READ
            | win32con.FILE_SHARE_WRITE
            | win32con.FILE_SHARE_DELETE,
            None,
            win32con.OPEN_EXISTING,
            win32con.FILE_ATTRIBUTE_NORMAL,
            None,
        )
    except pywintypes.error as exc:
        if exc.winerror in (2, 3):
            raise FileNotFoundError(path) from exc
        raise OSError(exc.strerror) from exc
    fd = msvcrt.open_osfhandle(handle.Detach(), os.O_RDONLY | os.O_BINARY)
    return os.fdopen(fd, "rb")


def _replace(tmp, path):
    # Windows MoveFileEx cannot replace a file while a viewer has it open.
    if os.name == "nt":
        try:
            import pywintypes
            import win32file
        except ImportError:
            pass
        else:
            try:
                win32file.ReplaceFile(str(tmp), str(path), None, 0)
            except pywintypes.error as exc:
                raise OSError(exc.strerror) from exc
            return
    tmp.replace(path)


def _complete_end(stream):
    end = stream.seek(0, os.SEEK_END)
    if not end:
        return 0
    stream.seek(end - 1)
    if stream.read(1) == b"\n":
        return end
    while end:
        start = max(0, end - 65536)
        stream.seek(start)
        pos = stream.read(end - start).rfind(b"\n")
        if pos >= 0:
            return start + pos + 1
        end = start
    return 0


def _trim(path, max_bytes, reserve):
    """Select the newest complete rows without decoding the entire journal."""
    target = min(max_bytes - reserve, int(max_bytes * 0.8))
    with _temporary(path) as tmp:
        with path.open("rb") as src, tmp.open("wb") as dst:
            size = _complete_end(src)
            src.seek(max(0, size - target - 1))
            if size > target:
                src.readline()
            while src.tell() < size:
                chunk = src.read(min(size - src.tell(), 256 * 1024))
                if not chunk:
                    raise OSError("Call log changed during trim")
                dst.write(chunk)
        _replace(tmp, path)


def _expire(path, cutoff):
    """Stream a snapshot without holding either writer lock."""
    with _temporary(path) as tmp:
        with open_reader(path) as src, tmp.open("wb") as dst:
            before = os.fstat(src.fileno())
            end = before.st_size
            while src.tell() < end:
                line = src.readline(end - src.tell())
                if not line.endswith(b"\n"):
                    break
                try:
                    row = json.loads(line.decode("utf8"))
                except (ValueError, RecursionError):
                    continue
                if isinstance(row, dict):
                    stamp = _timestamp(row)
                    if cutoff is None or stamp is None or stamp >= cutoff:
                        dst.write(line)
            kept = dst.tell()
            src.seek(max(0, end - 64))
            anchor = src.read(min(end, 64))
        with _LOCK, _locked(path) as acquired:
            if not acquired:
                return
            with path.open("rb") as src:
                after = os.fstat(src.fileno())
                if not os.path.samestat(before, after) or after.st_size < end:
                    return
                src.seek(end - len(anchor))
                if src.read(len(anchor)) != anchor:
                    return
                if kept != end and after.st_size > end:
                    with tmp.open("ab") as dst:
                        shutil.copyfileobj(src, dst, 256 * 1024)
            if kept != end:
                _replace(tmp, path)
            _mark(path, time.time())


_maintenance = threading.Lock()


def _cleanup(path, cutoff):
    start = time.perf_counter()
    try:
        _expire(path, cutoff)
    except (OSError, ValueError, OverflowError):
        _issue("cleanup_errors")
    finally:
        with _stats_lock:
            _stats["cleanups"] += 1
            _stats["cleanup_ms"] += round((time.perf_counter() - start) * 1000, 3)
        _maintenance.release()


def _schedule(path, size, cutoff):
    if not _maintenance.acquire(blocking=False):
        return
    if size < 1024**2:
        _cleanup(path, cutoff)
        return
    try:
        threading.Thread(
            target=_cleanup, args=(path, cutoff), daemon=True, name="call-log-cleanup"
        ).start()
    except RuntimeError:
        _maintenance.release()
        _issue("cleanup_errors")


def _append(path, data):
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    try:
        # A previous writer may have crashed mid-record. Discard just its tail.
        with os.fdopen(fd, "rb", closefd=False) as stream:
            end = _complete_end(stream)
            if end != stream.seek(0, os.SEEK_END):
                os.ftruncate(fd, end)
        pending = memoryview(data)
        while pending:
            count = os.write(fd, pending)
            if count <= 0:
                raise OSError("Incomplete call log write")
            pending = pending[count:]
    finally:
        os.close(fd)


_stats = {"skipped": 0, "cleanup_errors": 0, "cleanups": 0, "cleanup_ms": 0.0}
_stats_lock = threading.Lock()


def _issue(key):
    with _stats_lock:
        _stats[key] += 1


def stats():
    with _stats_lock:
        return dict(_stats)


def _write(path, data, now):
    max_bytes = _max_bytes()
    with _LOCK, _locked(path) as acquired:
        if not acquired or path.is_dir():
            _issue("skipped")
            return
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            size = 0
        if size + len(data) > max_bytes:
            _trim(path, max_bytes, len(data))
            size = path.stat().st_size
        due = _due(path, now, _cleanup_hours())
        if data:
            _append(path, data)
        if due and not size:
            _mark(path, now)
    if due and size:
        days = _retention_days()
        _schedule(path, size, now - days * 86400 if days else None)


def maintain():
    """Run cleanup independently of incoming tool calls."""
    try:
        if os.getenv(_PREFIX, "on").strip().lower() not in _DISABLED:
            path = log_path()
            if path.is_file():
                _write(path, b"", time.time())
    except (OSError, ValueError, OverflowError):
        _issue("cleanup_errors")


def _json(value):
    return json.dumps(value, ensure_ascii=False, default=str, allow_nan=False)


def _bounded(value, kind, default):
    try:
        limit = int(os.getenv(f"{_PREFIX}_{kind}_MAX", default))
    except ValueError:
        limit = default
    if limit < 0:
        limit = default
    if limit:
        encoded = _json(value)
        if len(encoded) > limit:
            return (
                f"{encoded[:limit]}\n...[truncated {len(encoded) - limit} chars]",
                True,
            )
    return value, False


def record(
    tool,
    args,
    result=None,
    *,
    error=None,
    ok=True,
    duration_ms=0.0,
    session="",
    protocol="",
    project_id="",
    server_id="",
):
    """Append a sanitized copy of one completed call without touching the caller's data."""
    try:
        if os.getenv(_PREFIX, "on").strip().lower() in _DISABLED:
            return
        path = log_path()
        now = time.time()
        row = {
            "ts": now,
            "time": _iso_time(now),
            "tool": tool,
            "project_id": _clean(project_id),
            "server_id": _clean(server_id),
            "session": session,
            "protocol": protocol,
            "ok": ok,
            "duration_ms": round(duration_ms, 3),
        }
        private = _private_path(args)
        row["args"], row["args_truncated"] = _bounded(_clean(args), "ARGS", 16384)
        output = _MASK if private and result is not None else _clean(result)
        row["result"], row["result_truncated"] = _bounded(output, "RESULT", 65536)
        if error is not None:
            message = _MASK if private else _clean(str(error))
            row["error"] = f"{type(error).__name__}: {message}"
        row["event_id"] = uuid.uuid4().hex
        data = _fit_record(row, _max_bytes())
        if data is not None:
            _write(path, data, now)
        else:
            _issue("skipped")
    except Exception:  # noqa: BLE001 -- stdio must remain untouched on failure.
        _issue("skipped")


def main(argv=None):
    import calllog_view

    calllog_view.main(argv)


if __name__ == "__main__":
    main()
