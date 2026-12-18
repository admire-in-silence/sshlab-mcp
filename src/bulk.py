"""File endpoints shared by the Windows client and the in-memory Linux worker."""

import base64
import hashlib
import os
import re
import shutil
import stat
import uuid
from pathlib import Path, PurePosixPath

BLOCK = 1024 * 1024
MAX_BLOCK = 4 * BLOCK
HASH_STEP = 64 * BLOCK
SUFFIXES = {
    ".pt",
    ".pth",
    ".ckpt",
    ".safetensors",
    ".state",
    ".onnx",
    ".bin",
    ".h5",
    ".pkl",
    ".npz",
    ".npy",
    ".tar",
    ".gz",
    ".tgz",
    ".xz",
    ".bz2",
    ".zst",
    ".zip",
    ".7z",
    ".rar",
    ".lz4",
    ".lmdb",
    ".mdb",
    ".parquet",
    ".hdf5",
}


def limits(side, write):
    if side == "remote":
        if "POLICY" in globals():
            cfg = globals()["POLICY"]
        else:
            import projects

            cfg = projects.current().remote_rules()
        return ((cfg["uploads"] + "/",) if write else cfg["downloads"]), ()
    if side != "local":
        raise ValueError("Unknown file endpoint")
    import projects

    p = projects.current()
    return projects.paths(p.local_files), p.external


def checked_path(root, name, side, write):
    roots, external = limits(side, write)
    if side == "local" and not write and name in external and os.name == "nt":
        path = Path(name)
    else:
        p = PurePosixPath(name)
        if (
            not name.startswith(roots)
            or p.as_posix() != name
            or p.is_absolute()
            or any(c in name for c in '\\:*?"<>|')
            or any(ord(c) < 32 for c in name)
            or any(
                x.startswith(".") or x.endswith((" ", ".")) or Path(x).is_reserved()
                for x in p.parts
            )
        ):
            raise ValueError("Use a permitted project-relative dataset or weight path")
        path = root / p
    if path.suffix.lower() not in SUFFIXES and not re.search(
        r"\.(zip|7z|tar|rar)\.\d{3,}$", name, re.IGNORECASE
    ):
        raise ValueError("Use a dataset archive, shard or model weight file")
    if (
        path.resolve() != path
        or path.is_symlink()
        or (side == "remote" and root.resolve() != root)
    ):
        raise ValueError("Links are not supported")
    return path


def fingerprint(path, partial=False):
    try:
        s = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(s.st_mode) or (partial and s.st_nlink != 1):
        raise ValueError(
            "Expected an unlinked, regular partial file"
            if partial
            else "Expected a regular file"
        )
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def require(path, expected, partial=False):
    if expected is None or fingerprint(path, partial) != expected:
        raise ValueError(
            "File changed. Check the source and destination before continuing."
        )


def fragment(path, key):
    if not re.fullmatch("[a-f0-9]{32}", key):
        raise ValueError("Invalid transfer ID")
    return path.with_name(".sshlab-mcp-" + key + ".part")


def available(path):
    parent = path.parent
    while not parent.exists():
        parent = parent.parent
    if not parent.is_dir():
        raise ValueError("A parent is not a directory")
    return shutil.disk_usage(parent).free


class Files:
    """Each process/session owns one incremental SHA-256 context. No state on disk except the partial file."""

    def __init__(self, root, side):
        self.root = root
        self.side = side
        self.context = None

    def handle(self, action, path, write, key="", **q):
        target = checked_path(self.root, path, self.side, write)
        if not write and (key or action in {"append", "publish"}):
            raise ValueError("Read-only file")
        file = fragment(target, key) if key else target
        if action == "stat":
            return {
                "stamp": fingerprint(file, bool(key)),
                "free": available(target) if write else None,
            }
        if action == "read":
            if write:
                raise ValueError("Use the source for reading")
            offset = q["offset"]
            require(file, q["stamp"])
            if offset < 0 or not 1 <= q["length"] <= MAX_BLOCK:
                raise ValueError("Invalid range")
            with file.open("rb") as f:
                if (
                    not os.path.samestat(os.fstat(f.fileno()), file.lstat())
                    or file.resolve() != file
                ):
                    raise ValueError("File changed before reading")
                f.seek(offset)
                data = f.read(q["length"])
            require(file, q["stamp"])
            if len(data) != q["length"]:
                raise ValueError("Unexpected end of file")
            return {
                "data": base64.b64encode(data).decode("ascii"),
                "sha": hashlib.sha256(data).hexdigest(),
            }
        if action == "hash":
            stamp = q["stamp"]
            require(file, stamp, bool(key))
            end = q["end"]
            if not 0 <= end <= stamp[2]:
                raise ValueError("Invalid length")
            token = q.get("token")
            if not token:
                self.context = (uuid.uuid4().hex, file, stamp, end, hashlib.sha256(), 0)
            ctx = self.context
            if not ctx or ctx[1:4] != (file, stamp, end) or (token and token != ctx[0]):
                raise ValueError("Stale hash context")
            token, _, _, _, hasher, pos = ctx
            chunk_size = q.get("chunk_size")
            if chunk_size and chunk_size not in (BLOCK, 2 * BLOCK, 4 * BLOCK):
                raise ValueError("Invalid verification chunk")
            chunks = []
            step = (
                HASH_STEP
                if not chunk_size
                else max(chunk_size, HASH_STEP // chunk_size * chunk_size)
            )
            stop = min(pos + step, end)
            with file.open("rb") as f:
                if (
                    not os.path.samestat(os.fstat(f.fileno()), file.lstat())
                    or file.resolve() != file
                ):
                    raise ValueError("File changed before hashing")
                f.seek(pos)
                while pos < stop:
                    data = f.read(min(chunk_size or BLOCK, stop - pos))
                    if not data:
                        raise ValueError("Unexpected end of file while hashing")
                    if chunk_size:
                        chunks.append(
                            [pos, len(data), hashlib.sha256(data).hexdigest()]
                        )
                    hasher.update(data)
                    pos += len(data)
            require(file, stamp, bool(key))
            self.context = (token, file, stamp, end, hasher, pos)
            return {
                "token": token,
                "bytes": pos,
                "sha": hasher.hexdigest() if pos == end else None,
                **({"chunks": chunks} if chunk_size else {}),
            }
        if not write or not key:
            raise ValueError("Partial file required")
        expected = q.get("replace_stamp")
        if fingerprint(target) != expected:
            raise ValueError("Destination already exists")
        if action == "append":
            data = base64.b64decode(q["data"], validate=True)
            if len(data) > MAX_BLOCK or hashlib.sha256(data).hexdigest() != q["sha"]:
                raise ValueError("Bad chunk checksum")
            stamp = q["stamp"]
            if stamp is not None:
                require(file, stamp, True)
            if q["offset"] != (stamp[2] if stamp else 0):
                raise ValueError("Unexpected offset")
            if stamp is None:
                target.parent.mkdir(parents=True, exist_ok=True)
                checked_path(self.root, path, self.side, True)
            with file.open("xb" if stamp is None else "ab", buffering=0) as f:
                opened = os.fstat(f.fileno())
                if (
                    not os.path.samestat(opened, file.lstat())
                    or file.resolve() != file
                    or opened.st_nlink != 1
                ):
                    raise ValueError("Partial identity changed")
                if stamp is not None:
                    require(file, stamp, True)
                if os.fstat(f.fileno()).st_size != q["offset"]:
                    raise ValueError("Concurrent write")
                if f.write(data) != len(data):
                    raise OSError("Short write")
            saved = fingerprint(file, True)
            if saved[2] != q["offset"] + len(data):
                raise ValueError("Unexpected partial length")
            return {"stamp": saved}
        if action == "publish":
            stamp = q["stamp"]
            require(file, stamp, True)
            ctx = self.context
            if (
                not ctx
                or ctx[1:4] != (file, stamp, stamp[2])
                or ctx[-1] != stamp[2]
                or ctx[4].hexdigest() != q["sha"]
            ):
                raise ValueError("Verified full file required before publication")
            with file.open("r+b") as f:
                os.fsync(f.fileno())
            require(file, stamp, True)
            # Same-directory hard link provides create-if-absent semantics on Linux and NTFS.
            checked_path(self.root, path, self.side, True)
            if expected is None:
                os.link(file, target)
                file.unlink()
            else:
                require(target, expected)
                os.replace(file, target)
            return {"stamp": fingerprint(target)}
        raise ValueError("Unsupported bulk operation")
