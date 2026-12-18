"""Small, read-only operations executed in the existing SSH interpreter. stdlib only."""

import base64
import fnmatch
import hashlib
import json
import os
import stat
import sys
import time
from collections import OrderedDict, deque
from pathlib import PurePosixPath


def project_rules():
    if "POLICY" in globals():
        return globals()["POLICY"]
    import projects

    return projects.current().remote_rules()


def allowed(name, directory, policy, rules):
    p = PurePosixPath(name)
    if any(part.startswith(".") for part in p.parts) or any(ord(c) < 32 for c in name):
        return False
    if p.name.endswith(("~", ".part", ".uploading", ".tmp", ".pyc")):
        return False
    if any(
        fnmatch.fnmatchcase(name, g) or p.match(g) for g in rules.get("exclude", [])
    ):
        return False
    cfg = project_rules()
    special = cfg["special"]
    if special and (name == special or name.startswith(special + "/")):
        if not (
            (name == special and directory)
            or (not directory and p.parent.as_posix() == special and p.suffix == ".py")
        ):
            return False
    elif policy == "code" and (
        any(part.lower() in cfg["protected"] for part in p.parts)
        or any(
            base and (name == base or name.startswith(base + "/"))
            for base in (*cfg["outputs"], cfg["datasets"], cfg["uploads"])
        )
        or (
            not directory
            and p.suffix.lower() not in cfg.get("index_extensions", cfg["extensions"])
        )
    ):
        return False
    return (
        directory
        or not rules.get("include")
        or any(p.match(g) or fnmatch.fnmatchcase(name, g) for g in rules["include"])
    )


def describe(path, name):
    s = path.lstat()
    if stat.S_ISLNK(s.st_mode) or not (
        stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode)
    ):
        raise ValueError("Not a directory or regular file")
    return [
        name,
        "dir" if stat.S_ISDIR(s.st_mode) else "file",
        s.st_size,
        s.st_mtime_ns,
        s.st_ctime_ns,
        str(s.st_dev),
        str(s.st_ino),
        s.st_nlink,
    ]


def absent(safe, name):
    """A missing file is evidence only if its parent and the name are stable."""
    parent = PurePosixPath(name).parent.as_posix()
    before = describe(safe(parent), parent)
    if before[1] != "dir":
        raise ValueError("No parent directory")
    with os.scandir(safe(parent)) as entries:
        if any(entry.name == PurePosixPath(name).name for entry in entries):
            raise ValueError("Unstable directory")
    if describe(safe(parent), parent) != before:
        raise ValueError("Unstable directory")
    return before


# Only names and digest states survive a page. Never keep OS handles or
# DirEntry objects. The offset and digest remain portable across reconnects.
_windows = OrderedDict()
_WINDOW_BYTES = 2 * 1024**2
_WINDOW_COUNT = 4
_WINDOW_TTL = 30


class Directory:
    def __init__(self, path, stamp, offset, expected):
        self.path = path
        self.stamp = stamp
        self.key = (path, tuple(stamp))
        self.offset = offset
        self.stream = None
        self.end = False
        self.names = deque()
        self.prefix = hashlib.sha256()
        self.expires = time.monotonic() + _WINDOW_TTL
        prior = _windows.pop(self.key, None)
        if (
            prior
            and offset
            and prior.offset == offset
            and prior.expires > time.monotonic()
            and prior.prefix.hexdigest() == expected
            and os.access(path, os.R_OK | os.X_OK)
        ):
            self.names, self.prefix = prior.names, prior.prefix
            self.end, self.expires = prior.end, prior.expires
        else:
            self.replay(expected)

    def replay(self, expected):
        digest = hashlib.sha256()
        stream = os.scandir(self.path)
        try:
            for _ in range(self.offset):
                item = next(stream, None)
                if item is None:
                    raise Reordered()
                digest.update(os.fsencode(item.name) + b"\0")
            if digest.hexdigest() != expected:
                raise Reordered()
        except BaseException:
            stream.close()
            raise
        self.stream = stream
        self.prefix = digest
        self.expires = time.monotonic() + _WINDOW_TTL

    def peek(self):
        if not self.names and not self.end:
            if self.stream is None:
                self.replay(self.prefix.hexdigest())
            item = next(self.stream, None)
            if item is None:
                self.end = True
            else:
                self.names.append(item.name)
        return self.names[0] if self.names else None

    def advance(self, current):
        self.prefix.update(os.fsencode(self.names.popleft()) + b"\0")
        self.offset += 1
        current[2] = self.offset
        current[4] = self.prefix.hexdigest()

    def remember(self, budget, until):
        if self.offset < 64 or time.monotonic() >= self.expires:
            return budget
        if self.stream is not None:
            size = sum(sys.getsizeof(n) + 16 for n in self.names)
            if size > _WINDOW_BYTES:
                return budget
            while budget > 0 and size < _WINDOW_BYTES and time.monotonic() < until:
                item = next(self.stream, None)
                if item is None:
                    self.end = True
                    break
                budget -= 1
                size += sys.getsizeof(item.name) + 16
                if size > _WINDOW_BYTES:
                    # Resume by replaying the validated prefix on exhaustion.
                    break
                self.names.append(item.name)
        if self.names or self.end:
            _windows[self.key] = self
            if len(_windows) > _WINDOW_COUNT:
                _windows.popitem(last=False)
        return budget

    def close(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = None


class Reordered(Exception):
    pass


def scan(safe, read_small, root, policy, rules, stack, limit, seconds):
    """Bounded DFS. Validate directory identity before every continuation."""
    streams = {}
    until = time.monotonic() + seconds
    try:
        result = scan_page(safe, root, policy, rules, stack, limit, until, streams)
        if result.get("stack"):
            budget = rules["max_directory_entries"] - result["seen"]
            for stream in reversed(list(streams.values())):
                budget = stream.remember(budget, until)
                name = stream.stamp[0]
                if (
                    stream.key in _windows
                    and describe(safe(name), name) != stream.stamp
                ):
                    _windows.pop(stream.key, None)
                    return {"unstable": name}
        return result
    except Reordered:
        return {"unstable": stack[-1][0]}
    finally:
        for stream in streams.values():
            stream.close()


def scan_page(safe, root, policy, rules, stack, limit, until, streams):
    page = []
    used = 0
    seen = 0

    def emit(row):
        nonlocal used
        cost = len(json.dumps(row).encode()) + 1
        if cost > rules["max_response_size"]:
            raise ValueError("A path exceeds max_response_size")
        if used + cost > rules["max_response_size"]:
            return False
        used += cost
        page.append(row)
        return True

    while (
        stack
        and len(page) < limit
        and seen < rules["max_directory_entries"]
        and time.monotonic() < until
    ):
        current = stack[-1]
        name, depth, offset, stamp = current[:4]
        if root != "." and name != root and not name.startswith(root + "/"):
            raise ValueError("Cursor outside workspace")
        path = safe(name)
        try:
            before = describe(path, name)
        except FileNotFoundError:
            if name == root and stamp is None and rules.get("single"):
                return {
                    "rows": [],
                    "stack": [],
                    "seen": seen,
                    "missing": absent(safe, name),
                }
            raise
        if stamp and before != stamp:
            return {"unstable": name}
        if offset < 0:
            if not allowed(name, before[1] == "dir", policy, rules):
                if name == root:
                    raise ValueError("Excluded root")
                stack.pop()
                continue
            if not emit(before):
                break
            if rules.get("single") and before[1] != "file":
                raise ValueError("Expected a single file")
            if before[1] != "dir" or depth >= rules["max_depth"]:
                stack.pop()
                continue
            current[2:] = [0, before, hashlib.sha256().hexdigest()]
            offset = 0
        if len(current) != 5:
            return {"unstable": name}
        if name not in streams:
            streams[name] = Directory(path, before, offset, current[4])
        entries = streams[name]
        while (
            len(page) < limit
            and seen < rules["max_directory_entries"]
            and time.monotonic() < until
        ):
            part = entries.peek()
            if part is None:
                streams.pop(name).close()
                stack.pop()
                break
            child = path / part
            seen += 1
            descend = False
            if not part.startswith(".") and not child.is_symlink():
                mode = child.lstat().st_mode
                directory = stat.S_ISDIR(mode)
                sub = (PurePosixPath(name) / part).as_posix()
                if (directory or stat.S_ISREG(mode)) and allowed(
                    sub, directory, policy, rules
                ):
                    if directory and depth + 1 < rules["max_depth"]:
                        descend = True
                    elif not emit(describe(safe(sub), sub)):
                        return {"rows": page, "stack": stack, "seen": seen}
            entries.advance(current)
            if descend:
                stack.append([sub, depth + 1, -1, None])
                break
        if describe(safe(name), name) != before:
            return {"unstable": name}
    return {"rows": page, "stack": stack, "seen": seen}


def confirm(safe, read_small, rows):
    for row in rows:
        if describe(safe(row[0]), row[0]) != row[:8]:
            return {"unstable": row[0]}
    return {"stable": True}


def tracked(safe, read_small, paths, max_response_size=524288, seconds=25):
    """Inspect registered files only and retain evidence for missing names."""
    until = time.monotonic() + seconds
    result = []
    missing = {}
    used = 0
    for name in paths:
        if used and time.monotonic() >= until:
            break
        try:
            row = describe(safe(name), name)
            if row[1] != "file":
                raise ValueError("Expected a registered file")
            parent = None
        except FileNotFoundError:
            parent = absent(safe, name)
            row = [name, parent]
        size = len(json.dumps(row).encode()) + 1
        if size > max_response_size:
            raise ValueError("A path exceeds max_response_size")
        if used + size > max_response_size:
            break
        used += size
        if parent is not None:
            missing[name] = parent
        else:
            result.append(row)
    return {"rows": result, "missing": missing}


def inspect(safe, read_small, paths, include_content=True, limit=2097152):
    total = 0
    result = {}
    for name in paths:
        path = safe(name)
        row = describe(path, name)
        item = {"entry": row}
        if include_content and row[1] == "file" and row[2] <= min(limit, 2097152):
            if total + row[2] > 3 * 1024 * 1024:
                break
            data = read_small(path)
            if describe(safe(name), name) != row:
                raise ValueError("Unstable file")
            item["sha256"] = hashlib.sha256(data).hexdigest()
            item["content"] = base64.b64encode(data).decode()
            total += len(data)
        result[name] = item
    return result


def snapshot(safe, read_small, script, config, manifest):
    """Collect actual small project sources and declared inputs. No imports of project code."""
    safe(script, True)
    prefix = max(
        (
            r
            for r in project_rules()["sources"]
            if r == "." or script.startswith(r + "/")
        ),
        key=len,
    )
    paths = {script}
    for top, dirs, files in os.walk(
        safe(prefix), onerror=lambda e: (_ for _ in ()).throw(e)
    ):
        rel = os.path.relpath(top, safe(".")).replace("\\", "/")
        dirs[:] = [
            d
            for d in dirs
            if allowed((PurePosixPath(rel) / d).as_posix(), True, "code", {})
            and not (safe(rel) / d).is_symlink()
        ]
        for f in files:
            name = (PurePosixPath(rel) / f).as_posix()
            if (
                allowed(name, False, "code", {})
                and PurePosixPath(f).suffix
                in {".py", ".sh", ".cpp", ".cu", ".h", ".c", ".hpp", ".cuh"}
                and not (safe(rel) / f).is_symlink()
            ):
                paths.add(name)
    paths.update(x for x in (config, manifest) if x)
    if len(paths) > 5000:
        raise ValueError("Source snapshot exceeds 5000 files")
    sizes = {n: safe(n).stat().st_size for n in sorted(paths)}
    if any(s > 2097152 for s in sizes.values()) or sum(sizes.values()) > 64 * 1024**2:
        raise ValueError("Select small code/config/manifest inputs for reproducibility")
    gitdir = safe(prefix) / ".git"
    commit = None
    if gitdir.is_dir() and gitdir.resolve() == gitdir:
        head = gitdir / "HEAD"
        if head.is_file() and head.resolve() == head:
            import re

            ref = read_small(head).decode("ascii", "replace").strip()
            if ref.startswith("ref: refs/"):
                name = ref[5:]
                if ".." not in name and re.fullmatch(r"refs/[A-Za-z0-9/_.-]+", name):
                    f = gitdir / name
                    if f.is_file() and f.resolve() == f:
                        ref = read_small(f).decode("ascii", "replace").strip()
                    elif (gitdir / "packed-refs").is_file() and (
                        gitdir / "packed-refs"
                    ).stat().st_size <= 2097152:
                        for line in (
                            read_small(gitdir / "packed-refs")
                            .decode("ascii", "replace")
                            .splitlines()
                        ):
                            if line.endswith(" " + name):
                                ref = line.split(" ")[0]
            if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", ref):
                commit = ref
    return {
        "paths": list(sizes),
        "git_commit": commit,
        "environment": {
            "python": sys.executable,
            "version": sys.version.split()[0],
            "platform": sys.platform,
        },
    }


def artifacts(safe, read_small, paths):
    result = []
    for name in paths:
        path = safe(name)
        if not path.exists():
            continue
        if path.is_dir():
            for child in path.iterdir():
                if (
                    child.is_symlink()
                    or child.name.startswith(".")
                    or not child.is_file()
                ):
                    continue
                if child.suffix.lower() in {
                    ".pth",
                    ".pt",
                    ".state",
                    ".ckpt",
                    ".log",
                    ".json",
                    ".csv",
                    ".tsv",
                    ".yaml",
                    ".yml",
                    ".safetensors",
                }:
                    item = (PurePosixPath(name) / child.name).as_posix()
                    result.append(describe(safe(item), item))
                if len(result) > 5000:
                    raise ValueError("Too many artifacts. Select explicit files")
        else:
            result.append(describe(path, name))
    return result


def slices(safe, read_small, path, offset=0, size=8192):
    f = safe(path)
    info = describe(f, path)
    if info[1] != "file":
        raise ValueError("Regular file required")
    start = max(0, info[2] - size) if offset < 0 else min(info[2], offset)
    with f.open("rb") as stream:
        if (
            not os.path.samestat(f.lstat(), os.fstat(stream.fileno()))
            or f.resolve() != f
        ):
            raise ValueError("File changed")
        stream.seek(start)
        data = stream.read(min(size, 65536))
    return {"text": data.decode("utf8", "replace"), "entry": info, "offset": start}
