"""Resumable one-file transfers. Data flows between endpoints, never through MCP tool results."""

import hashlib
import json
import re
import sqlite3
import time

import projects
from bulk import BLOCK, Files, checked_path


def endpoints(ssh, params, root):
    root = root or projects.current().local
    push = params["direction"] == "push"
    files = Files(root, "local")

    def local(action, **q):
        if not push and action in ("append", "publish"):
            if getattr(ssh, "profile", None):
                projects.verify(ssh.profile.project)
                ssh.profile.require("DOWNLOAD")
            check_replace(params)
            q["replace_stamp"] = params.get("replace_stamp")
        return files.handle(action, params["local_path"], not push, **q)

    def remote(action, **q):
        if push and action in ("append", "publish"):
            q["replace_stamp"] = params.get("replace_stamp")
        return ssh.call(
            "bulk", action=action, path=params["remote_path"], write=push, **q
        )

    return (local, remote) if push else (remote, local)


def check_replace(params):
    if (
        params.get("replace_stamp")
        and params["direction"] == "pull"
        and not params["local_path"].startswith(projects.current().results + "/")
    ):
        raise ValueError("Replace downloads only in the configured results folder")


def preview(
    ssh,
    local_path,
    remote_path,
    direction,
    sha256="",
    root=None,
    *,
    replace=False,
    chunk_mib=1,
    db=None,
    expected_id="",
):
    if direction not in ("push", "pull"):
        raise ValueError("Choose push or pull")
    if sha256 and not re.fullmatch("[a-fA-F0-9]{64}", sha256):
        raise ValueError("Invalid SHA-256")
    root = root or projects.current().local
    checked_path(root, local_path, "local", direction == "pull")
    params = {
        "direction": direction,
        "local_path": local_path,
        "remote_path": remote_path,
        "sha256": sha256.lower(),
    }
    if getattr(ssh, "profile", None) is not None:
        params["server_scope"] = ssh.profile.scope
    source, dest = endpoints(ssh, params, root)
    stamp = source("stat")["stamp"]
    if not stamp:
        raise ValueError("Source unavailable")
    params["source"] = stamp
    target = dest("stat")
    if chunk_mib is not None and chunk_mib not in (1, 2, 4):
        raise ValueError("Choose 1, 2 or 4 MiB")
    comparison = {}
    if target["stamp"] and not replace:
        if target["stamp"][2] == stamp[2]:
            a = checksum(source, stamp, stamp[2], "", lambda n: None)
            b = checksum(dest, target["stamp"], stamp[2], "", lambda n: None)
            if (
                source("stat")["stamp"] != stamp
                or dest("stat")["stamp"] != target["stamp"]
            ):
                raise ValueError("Files changed during preview")
            if params["sha256"] and params["sha256"] != a:
                raise ValueError("Source differs from supplied SHA-256")
            comparison = {"identical": a == b, "source_sha256": a, "target_sha256": b}
        else:
            comparison = {"identical": False}
        if not comparison["identical"]:
            comparison["warning"] = (
                "Different destination exists. Replacement requires an explicit new preview."
            )
    if replace:
        if not target["stamp"]:
            raise ValueError("Target changed. Preview again.")
        params["replace_stamp"] = target["stamp"]
        check_replace(params)
    # The 1 MiB identity deliberately has no chunk_size field.
    candidates = {}
    for mib in (4, 1, 2) if chunk_mib is None else (chunk_mib,):
        variant = params if mib == 1 else dict(params, chunk_size=mib * BLOCK)
        candidates[identity(variant)] = variant
    key = next(iter(candidates))
    if expected_id:
        if expected_id not in candidates:
            raise ValueError("Source changed or destination changed. Preview again.")
        key = expected_id
    elif chunk_mib is None and db is not None:
        with db.db() as c:
            existing = c.execute(
                """SELECT id FROM work WHERE id IN (?,?,?) AND kind='transfer'
                   AND state!='complete' ORDER BY active DESC,updated DESC LIMIT 1""",
                tuple(candidates),
            ).fetchone()
        if existing:
            key = existing[0]
    params = candidates[key]
    part = dest("stat", key=key)["stamp"]
    saved = part[2] if part else 0
    state = (
        "exists"
        if target["stamp"] and not replace
        else "invalid_partial"
        if saved > stamp[2]
        else "insufficient_space"
        if target["free"] < stamp[2] - saved
        else "resume"
        if part
        else "replace"
        if replace
        else "create"
    )
    return {
        "transfer_id": key,
        "action": state,
        "size": stamp[2],
        "saved": saved,
        "free": target["free"],
        "params": params,
        **comparison,
    }


def identity(params):
    return hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:32]


def enqueue(
    db,
    ssh,
    local_path,
    remote_path,
    direction,
    transfer_id,
    sha256="",
    root=None,
    *,
    replace=False,
    chunk_mib=1,
):
    p = preview(
        ssh,
        local_path,
        remote_path,
        direction,
        sha256,
        root,
        replace=replace,
        chunk_mib=chunk_mib,
        expected_id=transfer_id,
    )
    if p["transfer_id"] != transfer_id:
        raise ValueError("Source changed or destination changed. Preview again.")
    if p["action"] not in ("create", "resume", "replace"):
        raise ValueError("Cannot transfer: " + p["action"])
    return db.enqueue(transfer_id, "transfer", p["params"], restart_complete=True)


class Paused(Exception):
    pass


def checksum(endpoint, stamp, end, key, update, chunk_size=None, chunks=None):
    token = None
    resets = 0
    while True:
        try:
            result = endpoint(
                "hash",
                stamp=stamp,
                end=end,
                key=key,
                token=token,
                **({"chunk_size": chunk_size} if chunk_size else {}),
            )
        except ValueError as exc:
            if "Stale hash context" not in str(exc):
                raise
            resets += 1
            if resets > 1:
                raise ConnectionError("Interrupted verification") from None
            token = None
            if chunks is not None:
                chunks.clear()
            continue
        if chunks is not None:
            chunks.extend(result.get("chunks", []))
        update(result["bytes"])
        if result["sha"]:
            return result["sha"]
        token = result["token"]


def run(db, ssh, row, root=None):
    params, key = row["params"], row["id"]
    if getattr(ssh, "profile", None) is not None and (
        db.profile is None
        or db.profile.scope != ssh.profile.scope
        or params.get("server_scope") != ssh.profile.scope
    ):
        raise ValueError("Transfer belongs to another server")
    if identity(params) != key:
        raise ValueError("Invalid transfer metadata")
    if getattr(ssh, "profile", None):
        if (
            ssh.profile.project != projects.current()
            or db.profile.project != projects.current()
        ):
            raise ValueError("Transfer belongs to another project")
        ssh.profile.require("UPLOAD" if params["direction"] == "push" else "DOWNLOAD")
    check_replace(params)
    source, dest = endpoints(ssh, params, root)
    stamp = params["source"]
    total = stamp[2]
    if source("stat")["stamp"] != stamp:
        raise ValueError("Source changed; start a new preview")
    existing = dest("stat")
    replacing = params.get("replace_stamp")
    changed = existing["stamp"] != replacing
    if not existing["stamp"] and replacing:
        raise ValueError("Target changed. Preview again.")
    partial = dest("stat", key=key)["stamp"] if not changed else None
    saved = partial[2] if partial else 0
    start = saved
    detail = {"size": total, "bytes": saved, "resumed_from": saved}

    pending = []

    def flush(c):
        c.executemany(
            "INSERT OR REPLACE INTO transfer_chunks VALUES (?,?,?,?)", pending
        )

    def progress(state, count=0):
        detail.update(phase=state, checked=count, bytes=saved)
        if not db.record(
            key,
            state,
            detail,
            revision=row["revision"],
            hook=flush if pending else None,
        ):
            raise Paused
        pending.clear()

    def hashfile(ep, st, n, token, state):
        return checksum(ep, st, n, token, lambda count: progress(state, count))

    def check_source():
        if source("stat")["stamp"] != stamp:
            raise ValueError("Source changed during transfer")

    def confirm(expected):
        if params["sha256"] and expected != params["sha256"]:
            raise ValueError("Source differs from supplied SHA-256")

    def complete(sha, target_stamp):
        detail.update(sha256=sha, bytes=total, phase="complete", checked=total)
        remote_stamp = target_stamp if params["direction"] == "push" else stamp
        detail["remote_stamp"] = remote_stamp
        if db.profile:
            try:
                import indexing

                indexing.point(
                    db,
                    {
                        "entry": [
                            params["remote_path"],
                            "file",
                            *remote_stamp[2:],
                            str(remote_stamp[0]),
                            str(remote_stamp[1]),
                            1,
                        ],
                        "sha256": sha,
                    },
                    "transfer",
                    True,
                )
            except (OSError, ValueError, RuntimeError, sqlite3.Error):
                detail["warning"] = "Transfer verified. Index refresh required."
        label = "上传完成" if params["direction"] == "push" else "下载完成"
        db.record(
            key,
            "complete",
            detail,
            finish=True,
            revision=row["revision"],
            event=(
                "complete",
                label,
                f"{params['remote_path']}  {total:,} 字节，SHA-256 {sha}，两端校验一致。",
            ),
        )

    if changed:
        # The final publish reply may have been lost after a successful, atomic link.
        if existing["stamp"][2] != total:
            raise ValueError("Destination already exists")
        sha = hashfile(source, stamp, total, "", "checking_source")
        confirm(sha)
        if sha != hashfile(dest, existing["stamp"], total, "", "checking_target"):
            raise ValueError("Different destination exists")
        check_source()
        if dest("stat")["stamp"] != existing["stamp"]:
            raise ValueError("Target changed during verification")
        complete(sha, existing["stamp"])
        return
    if saved > total:
        raise ValueError("Partial file longer than source")
    if total - saved > existing["free"]:
        raise ValueError("Insufficient space")
    if saved:
        verified_chunks = []
        chunk_size = params.get("chunk_size", BLOCK)
        prefix = checksum(
            source,
            stamp,
            saved,
            "",
            lambda n: progress("checking_prefix", n),
            chunk_size,
            verified_chunks,
        )
        if prefix != hashfile(dest, partial, saved, key, "checking_partial"):
            raise ValueError(
                "Partial checksum mismatch. Keep it for inspection and use a new destination."
            )
        # Rebuild entries lost after a committed chunk or a process interruption.
        # A fully rehashed prefix is authoritative. Historical work and partial bytes stay intact.
        if sum(x[1] for x in verified_chunks) != saved:
            raise ValueError("Incomplete chunk verification")
        with db.write() as c:
            active = c.execute(
                "SELECT active,revision FROM work WHERE id=?", (key,)
            ).fetchone()
            if not active["active"] or active["revision"] != row["revision"]:
                raise Paused
            c.execute("DELETE FROM transfer_chunks WHERE transfer_id=?", (key,))
            c.executemany(
                "INSERT INTO transfer_chunks VALUES (?,?,?,?)",
                [(key, *r) for r in verified_chunks],
            )
    progress("copying")
    tick = began = time.monotonic()
    while saved < total or partial is None:
        with db.db() as c:
            if not c.execute(
                "SELECT 1 FROM work WHERE id=? AND active=1 AND revision=?",
                (key, row["revision"]),
            ).fetchone():
                raise Paused
        if total:
            block = source(
                "read",
                stamp=stamp,
                offset=saved,
                length=min(
                    params.get("chunk_size", BLOCK)
                    - saved % params.get("chunk_size", BLOCK),
                    total - saved,
                ),
            )
        else:
            block = {"data": "", "sha": hashlib.sha256(b"").hexdigest()}
        partial = dest("append", stamp=partial, key=key, offset=saved, **block)["stamp"]
        chunk_start = saved - saved % params.get("chunk_size", BLOCK)
        if chunk_start != saved:
            block = source(
                "read", stamp=stamp, offset=chunk_start, length=partial[2] - chunk_start
            )
        # Interrupted bytes are rehashed on resume. Commit these records with
        # progress under the revision check in Ledger.record().
        pending.append((key, chunk_start, partial[2] - chunk_start, block["sha"]))
        saved = partial[2]
        now = time.monotonic()
        if len(pending) >= 16 or now - tick >= 1 or saved == total:
            rate = (saved - start) / max(0.001, now - began)
            detail.update(
                bytes_per_second=int(rate),
                eta_seconds=round((total - saved) / rate) if rate else None,
            )
            progress("copying")
            tick = now
    sha = hashfile(source, stamp, total, "", "checking_source")
    confirm(sha)
    if sha != hashfile(dest, partial, total, key, "checking_target"):
        raise ValueError("Final SHA-256 mismatch")
    check_source()
    progress("publishing", total)
    try:
        target = dest("publish", stamp=partial, key=key, sha=sha)
    except ValueError as exc:
        if "Verified full file required" in str(exc):
            raise ConnectionError("Interrupted verification") from None
        raise
    complete(sha, target["stamp"])


def verify(db, ssh, key, root=None):
    row = db.get(key, "transfer")
    p = row["params"]
    if identity(p) != key or (
        db.profile and p.get("server_scope") != ssh.profile.scope
    ):
        raise ValueError("Invalid transfer identity")
    a, b = endpoints(ssh, p, root)
    stamps = [ep("stat")["stamp"] for ep in (a, b)]
    if not all(stamps) or stamps[0] != p["source"]:
        raise ValueError("Missing file or changed source")
    hashes = [
        checksum(ep, st, st[2], "", lambda n: None) for ep, st in zip((a, b), stamps)
    ]
    if any(ep("stat")["stamp"] != st for ep, st in zip((a, b), stamps)):
        raise ValueError("File changed during verification")
    expected = row["detail"].get("sha256") or p.get("sha256") or hashes[0]
    if hashes[0] == hashes[1] == expected and db.profile:
        import indexing

        remote_stamp = stamps[1 if p["direction"] == "push" else 0]
        indexing.point(
            db,
            {
                "entry": [
                    p["remote_path"],
                    "file",
                    *remote_stamp[2:],
                    str(remote_stamp[0]),
                    str(remote_stamp[1]),
                    1,
                ],
                "sha256": expected,
            },
            "transfer",
            True,
        )
    return {
        "transfer_id": key,
        "verified": hashes[0] == hashes[1] == expected,
        "source_sha256": hashes[0],
        "target_sha256": hashes[1],
    }
