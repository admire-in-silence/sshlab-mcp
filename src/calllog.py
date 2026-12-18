"""Local-only MCP call journal and Git Bash viewer. Never print from record()."""

import argparse
import json
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import projects

_LOCK = threading.Lock()
_PREFIX = "SSHLAB_MCP_CALL_LOG"
_DISABLED = {"0", "off", "false", "no", "disable"}
_MASK = "[redacted]"
_CHUNK = 64 * 1024
_DEFAULT_MAX_BYTES = 30 * 1024 * 1024
_DEFAULT_RETENTION_DAYS = 30
_DEFAULT_CLEANUP_HOURS = 24
_LOCK_WAIT = 1.0
_DEFAULT_LOG_DIR = Path(__file__).resolve().parents[1] / "logs"

# Prefer dropping a suspicious free-text value to guessing where a secret ends.
# This includes errors and rejected command lines, before any size truncation.
_CREDENTIAL = (
    r"password|passwd|passphrase|secret|credential|api[ _-]?key|private[ _-]?key|"
    r"access[ _-]?key|token|authorization|cookie|密码|口令|密钥|私钥|令牌|凭据"
)
_SECRET = re.compile(
    _CREDENTIAL + r"|auth[ _-]?key|(?:^|[_.-])(?:pwd|auth|key|session[_-]?id)$",
    re.IGNORECASE,
)
_CONNECTION = {"host", "hostname", "port", "user", "username", "proxy", "host_key"}
_TEXT = re.compile(
    r"-----\s*(?:begin|end) [^-\r\n]*private key|"
    r"(?:bearer|basic)\s+\S+|"
    r"sk-[a-z0-9_-]{16,}|gh[pousr]_[a-z0-9]{20,}|github_pat_\w{20,}|"
    r"akia[a-z0-9]{16}|eyj[\w-]+\.[\w-]+\.[\w-]+|"
    r"\[(?:servers|projects)\.[\w.-]+\]|"
    rf"(?:{_CREDENTIAL}|pwd|username|hostname|host|auth)"
    r"(?:[_.-][\w.-]{1,64}|key|id)?[\"']?\s*[:=：]|"
    rf"setenv\s+[\w.-]{{0,64}}(?:{_CREDENTIAL}|pwd|auth)\s+\S+|"
    r"key[\"']?\s*[:=]\s*[\"']|"
    r"-{1,2}(?=\w)[\w.-]{0,48}"
    rf"(?:{_CREDENTIAL}|pwd|auth|key|username|user|host)"
    r"(?:[_.-][\w.-]{1,64})?(?:\s|=)|"
    r"-[pu]\s+\S+|(?:ssh|scp|sftp)(?:\.exe)?\s+(?:-\S+|[\w-]+\.[\w.-]+)",
)
_USERINFO = re.compile(
    r"://[^\s/]*@|\b[^\s:@/]{1,128}:[^\s@/]{1,256}@[a-z0-9.-]+|"
    r"\b[\w.-]{1,64}@[\w.-]+(?::\d+)?\b",
    re.IGNORECASE,
)
_PRIVATE_FILE = re.compile(
    r"(?:^|[/\\])(?:servers\.toml|projects\.toml|\.env(?:\..*)?|"
    r"\.netrc|_netrc|\.git-credentials|\.npmrc|\.pypirc|"
    r"credentials?(?:\..*)?|secrets?(?:\..*)?|id_(?:rsa|dsa|ecdsa|ed25519)|"
    r"(?:ssh[_-]?config|known_hosts|authorized_keys|kubeconfig)|"
    r"[^/\\]*\.(?:pem|pfx|p12|key|ppk)|call-log\.jsonl)$|"
    r"(?:^|[/\\])\.(?:ssh|aws|kube|codex)[/\\]",
    re.IGNORECASE,
)
_PATH_FIELDS = {
    "path",
    "paths",
    "snapshot_path",
    "left",
    "right",
    "config_path",
    "dataset_manifest",
    "artifact_paths",
    "verify_paths",
    "local_path",
    "remote_path",
    "file",
    "filename",
}
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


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
    """Cross-process lock beside the log; non-blocking retry up to _LOCK_WAIT."""
    try:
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
            try:
                yield True
            finally:
                try:
                    handle.seek(0)
                    if os.name == "nt":
                        import msvcrt

                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(handle, fcntl.LOCK_UN)
                except OSError:
                    pass
    except OSError:
        yield False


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


def _compact(path, *, max_bytes, cutoff=None, reserve=0, trim=False):
    """Rewrite the log in place: drop corrupt/incomplete lines, expired records, and oldest lines over the cap."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return
    kept = []
    for line in raw.splitlines(keepends=True):
        if not line.endswith(b"\n"):
            continue
        try:
            row = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            continue
        if not isinstance(row, dict):
            continue
        stamp = _timestamp(row)
        if cutoff is not None and stamp is not None and stamp < cutoff:
            continue
        kept.append((line, len(line)))
    total = sum(size for _, size in kept)
    limit = max(max_bytes - reserve, 0)
    target = min(limit, int(max_bytes * 0.8)) if trim else limit
    while kept and total > target:
        _, size = kept.pop(0)
        total -= size
    blob = b"".join(line for line, _ in kept)
    with path.open("r+b") as stream:
        stream.seek(0)
        stream.write(blob)
        stream.truncate()


def _append(path, data):
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    try:
        pending = memoryview(data)
        while pending:
            count = os.write(fd, pending)
            if count <= 0:
                break
            pending = pending[count:]
    finally:
        os.close(fd)


def _write(path, data, now):
    max_bytes = _max_bytes()
    days = _retention_days()
    hours = _cleanup_hours()
    cutoff = now - days * 86400 if days > 0 else None
    with _LOCK:
        with _locked(path) as acquired:
            if not acquired or path.is_dir():
                return
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                size = 0
            due = _due(path, now, hours)
            over = size + len(data) > max_bytes
            if over or (due and path.exists()):
                _compact(
                    path,
                    max_bytes=max_bytes,
                    cutoff=cutoff if due else None,
                    reserve=len(data),
                    trim=over,
                )
                try:
                    size = path.stat().st_size
                except FileNotFoundError:
                    size = 0
            if due:
                _mark(path, now)
            if size + len(data) > max_bytes:
                return
            _append(path, data)


def maintain():
    """Run due cleanup at MCP startup without appending a record."""
    try:
        if os.getenv(_PREFIX, "on").strip().lower() in _DISABLED:
            return
        path = log_path()
        if not path.is_file():
            return
        now = time.time()
        max_bytes = _max_bytes()
        days = _retention_days()
        with _LOCK:
            with _locked(path) as acquired:
                if not acquired:
                    return
                try:
                    size = path.stat().st_size
                except FileNotFoundError:
                    return
                due = _due(path, now, _cleanup_hours())
                over = size > max_bytes
                if due or over:
                    _compact(
                        path,
                        max_bytes=max_bytes,
                        cutoff=now - days * 86400 if due and days > 0 else None,
                        reserve=0,
                        trim=over,
                    )
                if due:
                    _mark(path, now)
    except Exception:  # noqa: BLE001 -- maintenance must never block startup
        pass


def _private_path(data):
    if not isinstance(data, dict):
        return False
    for key, value in data.items():
        if key not in _PATH_FIELDS:
            continue
        for name in value if isinstance(value, (tuple, list)) else (value,):
            if isinstance(name, str) and _PRIVATE_FILE.search(name):
                return True
    return False


def _clean(value):
    if isinstance(value, dict):
        if _private_path(value):
            return _MASK
        # search_config returns {key: "train.lr", value: ...}. Check the
        # field name before retaining either the label or the associated value.
        for label in ("key", "field", "name"):
            if label == "name" and value.keys().isdisjoint(
                ("value", "before", "after")
            ):
                continue
            name = value.get(label)
            if isinstance(name, str) and (
                _SECRET.search(name) or name.lower().split(".")[-1] in _CONNECTION
            ):
                return _MASK
        safe = {}
        for key, item in value.items():
            key = str(key)
            field_name = key == "key" and "value" in value
            sensitive = key.lower() in _CONNECTION or (
                _SECRET.search(key) and not field_name
            )
            safe[_clean(key)] = _MASK if sensitive else _clean(item)
        return safe
    if isinstance(value, (list, tuple)):
        items = []
        hide_next = False
        for part in value:
            items.append(_MASK if hide_next else _clean(part))
            hide_next = False
            if isinstance(part, str) and part.startswith("-") and "=" not in part:
                flag = part.lstrip("-").lower()
                hide_next = (
                    flag in _CONNECTION
                    or flag in ("p", "u")
                    or bool(_SECRET.search(flag))
                )
            elif isinstance(part, str) and part.lower() in ("bearer", "basic"):
                hide_next = True
        return items
    if value is None or isinstance(value, (int, float, bool)):
        return value
    text = str(value)
    if ("@" in text and _USERINFO.search(text)) or _TEXT.search(text.lower()):
        return _MASK
    return text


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
        data = _fit_record(row, _max_bytes())
        if data is not None:
            _write(path, data, now)
    except Exception:  # noqa: BLE001, S110 -- stdio must remain untouched on failure.
        pass


def _parse(raw, tool, match=None):
    try:
        line = raw.decode("utf-8").removesuffix("\r")
        row = json.loads(line)
        if not isinstance(row, dict) or not isinstance(row.get("tool"), str):
            return None
        if tool in row["tool"] and (match is None or match(row)):
            return line, row
    except (ValueError, RecursionError):
        pass
    return None


def _tail(stream, end, count, tool, match=None):
    """Scan complete records backwards. Also return the unfinished UTF-8 suffix."""
    if end and count == 0:
        # A complete file needs no history read for --follow -n 0.
        stream.seek(end - 1)
        if stream.read(1) == b"\n":
            return (), b""
    found = []
    fragments = []
    pending = None
    while end:
        size = min(_CHUNK, end)
        end -= size
        stream.seek(end)
        parts = stream.read(size).split(b"\n")
        for part in reversed(parts[1:]):
            fragments.append(part)
            raw = b"".join(reversed(fragments))
            fragments.clear()
            if pending is None:
                pending = raw
            else:
                item = _parse(raw, tool, match)
                if item is not None:
                    found.append(item)
            if len(found) == count:
                return reversed(found), pending
        fragments.append(parts[0])
    raw = b"".join(reversed(fragments))
    if pending is None:
        pending = raw
    elif count:
        item = _parse(raw, tool, match)
        if item is not None:
            found.append(item)
    return reversed(found), pending


def _safe(text):
    return _CONTROL.sub(lambda m: ascii(m[0])[1:-1], str(text))


def _display(item, raw):
    line, row = item
    if raw:
        print(line, flush=True)
        return
    try:
        when = _timestamp(row)
        if when is None:
            return
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(when))
        elapsed = f"{float(row['duration_ms']):.1f}"
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return
    status = "OK" if row.get("ok") else "ERROR"
    print(
        f"[{stamp}] {_safe(row['tool'])}  {status}  {elapsed} ms  "
        f"project={_safe(row.get('project_id') or '-')} "
        f"server={_safe(row.get('server_id') or '-')}"
    )
    for field, label in (("args", "输入"), ("result", "输出"), ("error", "错误")):
        value = row.get(field)
        if value is None:
            continue
        text = (
            value
            if isinstance(value, str)
            else json.dumps(value, ensure_ascii=False, indent=2)
        )
        print(f"  {label}:")
        for part in text.split("\n"):
            print("    " + _safe(part))
    print(flush=True)


def _row_filter(opts):
    since = getattr(opts, "since_ts", None)
    until = getattr(opts, "until_ts", None)
    errors = getattr(opts, "errors", False)

    def match(row):
        if errors and row.get("ok") is not False:
            return False
        if since is not None or until is not None:
            stamp = _timestamp(row)
            if stamp is None:
                return False
            if since is not None and stamp < since:
                return False
            if until is not None and stamp > until:
                return False
        return True

    return match


def _parse_time_arg(value, end_of_day=False):
    text = value.strip()
    if not text:
        raise ValueError("empty time")
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if fmt == "%Y-%m-%d" and end_of_day:
            parsed = parsed.replace(hour=23, minute=59, second=59, microsecond=999999)
        return parsed.astimezone().timestamp()
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.timestamp()


def _watch(path, opts, notice):
    empty = "尚无记录，等待新调用。按 Ctrl+C 退出。" if opts.follow else "尚无记录。"
    initial = True
    missing = False
    identity = None
    offset = 0
    pending = bytearray()
    anchor = b""
    match = _row_filter(opts)
    while True:
        try:
            # Reopen on each poll so the file can be removed or rotated on Windows.
            with path.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                current = (stat.st_dev, stat.st_ino)
                end = stat.st_size
                if identity != current or end < offset:
                    offset = 0
                elif anchor:
                    # A file can be truncated and regrow between two polls.
                    stream.seek(offset - len(anchor))
                    if stream.read(len(anchor)) != anchor:
                        offset = 0
                if not offset:
                    pending.clear()
                identity = current
                missing = False
                if initial and not opts.from_start:
                    items, suffix = _tail(stream, end, opts.lines, opts.tool, match)
                    pending.extend(suffix)
                    offset = end
                    for item in items:
                        _display(item, opts.json)
                stream.seek(offset)
                while offset < end:
                    part = stream.readline(min(_CHUNK, end - offset))
                    if not part:
                        break
                    offset += len(part)
                    pending.extend(part)
                    if pending.endswith(b"\n"):
                        pending.pop()
                        item = _parse(pending, opts.tool, match)
                        pending.clear()
                        if item is not None:
                            _display(item, opts.json)
                stream.seek(max(0, offset - 64))
                anchor = stream.read(min(offset, 64))
                if initial and not end:
                    print(empty, file=notice, flush=True)
        except FileNotFoundError:
            if not missing:
                print(empty, file=notice, flush=True)
            missing = True
            identity = None
        if not opts.follow:
            return
        initial = False
        time.sleep(0.5)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        prog="sshlab-mcp.sh calls", description="查看本机各项目的 MCP 工具调用记录。"
    )
    parser.add_argument(
        "-f", "--follow", action="store_true", help="持续显示新记录，Ctrl+C 退出"
    )
    parser.add_argument(
        "-n", "--lines", type=int, default=10, help="最近匹配条数，默认 10"
    )
    parser.add_argument(
        "--from-start", action="store_true", help="从文件开头显示全部匹配记录"
    )
    parser.add_argument(
        "--tool", default="", metavar="SUBSTR", help="工具名包含指定文字"
    )
    parser.add_argument(
        "--since",
        default="",
        metavar="TIME",
        help="起始时间（含），如 2026-12-18 或 2026-12-18 22:00:00",
    )
    parser.add_argument(
        "--until",
        default="",
        metavar="TIME",
        help="结束时间（含），仅日期时包含当天",
    )
    parser.add_argument("--errors", action="store_true", help="只显示失败调用")
    parser.add_argument(
        "--json", action="store_true", help="标准输出只显示原始 JSON 行"
    )
    opts = parser.parse_args(argv)
    if opts.lines < 0:
        parser.error("条数不能小于 0")
    try:
        opts.since_ts = _parse_time_arg(opts.since) if opts.since else None
        opts.until_ts = (
            _parse_time_arg(opts.until, end_of_day=True) if opts.until else None
        )
    except ValueError:
        parser.error("时间格式无效，应为 YYYY-MM-DD、YYYY-MM-DD HH:MM[:SS] 或 ISO-8601")
    if (
        opts.since_ts is not None
        and opts.until_ts is not None
        and opts.since_ts > opts.until_ts
    ):
        parser.error("起始时间不能晚于结束时间")
    path = log_path()
    notice = sys.stderr if opts.json else sys.stdout
    print(f"日志: {_safe(path)}", file=notice, flush=True)
    try:
        _watch(path, opts, notice)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
