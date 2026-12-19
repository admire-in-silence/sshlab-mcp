"""Read-only Git Bash call journal viewer."""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime

from calllog import _timestamp, log_path, open_reader

_CHUNK = 64 * 1024
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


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


def _resume(stream, end, anchor):
    """Find the last emitted event after the writer discarded a prefix."""
    match = re.search(rb'"event_id":\s*"[0-9a-f]{32}"}\r?\n$', anchor)
    if not match:
        return 0
    marker = match[0]
    # Search backwards in blocks. The usual match is in the last block.
    suffix = b""
    while end:
        start = max(0, end - 65536)
        stream.seek(start)
        block = stream.read(end - start) + suffix
        pos = block.rfind(marker)
        if pos >= 0:
            return start + pos + len(marker)
        suffix = block[: len(marker) - 1]
        end = start
    return 0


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
            with open_reader(path) as stream:
                stat = os.fstat(stream.fileno())
                current = (stat.st_dev, stat.st_ino)
                end = stat.st_size
                if identity != current or end < offset:
                    offset = _resume(stream, end, anchor)
                    pending.clear()
                elif anchor:
                    # A file can be truncated and regrow between two polls.
                    stream.seek(offset - len(anchor))
                    if stream.read(len(anchor)) != anchor:
                        offset = _resume(stream, end, anchor)
                        pending.clear()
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
