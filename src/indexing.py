"""Snapshot and change journal. No background polling. All paths are relative to the server root."""

import base64
import collections
import json
import re
import time
import uuid
from pathlib import PurePosixPath

import projects
import remote_files
import schema
from structure import differences, encode, parse, sha

LIMITS = {
    "max_files": 5000,
    "max_scan_duration": 25,
    "max_directory_entries": 10000,
    "max_response_size": 512 * 1024,
    "max_hash_size": 2097152,
    "max_concurrent_scans": 1,
    "max_depth": 32,
}
MAX = {
    "max_files": 100000,
    "max_scan_duration": 120,
    "max_directory_entries": 100000,
    "max_response_size": 2097152,
    "max_hash_size": 2097152,
    "max_concurrent_scans": 4,
    "max_depth": 64,
}


def path(value):
    p = PurePosixPath(value)
    if (
        not value
        or (value == ".." or ".." in p.parts)
        or p.is_absolute()
        or p.as_posix() != value
        or any(part.startswith(".") for part in p.parts)
        or any(ord(c) < 32 or c in ":\\" for c in value)
    ):
        raise ValueError("Expected a normalized workspace-relative path")
    return value


def inside(name, root):
    return root == "." or name == root or name.startswith(root + "/")


def settings(rules, policy):
    opts = dict(
        LIMITS, include=[], exclude=[], single=False, hash_small=policy == "code"
    )
    if not isinstance(rules, dict) or rules.keys() - opts.keys():
        raise ValueError("Unknown index rule")
    opts.update(rules)
    for k, cap in MAX.items():
        if (
            type(opts[k]) is not int
            or not (0 if k in ("max_hash_size", "max_depth") else 1) <= opts[k] <= cap
        ):
            raise ValueError("Invalid index limit " + k)
    if opts["max_response_size"] < 1024:
        raise ValueError("Response budget below 1024 bytes")
    for k in ("include", "exclude"):
        if not isinstance(opts[k], list) or any(
            not isinstance(s, str) or not s or len(s) > 256 for s in opts[k]
        ):
            raise ValueError("Expected glob list")
    if not all(type(opts[k]) is bool for k in ("hash_small", "single")):
        raise ValueError("Expected boolean option")
    return opts


def ensure(db):
    """Reconcile project scopes without resetting user settings or activity history."""
    project = projects.current()
    if db.profile and db.profile.project != project:
        raise projects.ProjectError("索引与项目绑定不符。")
    defaults = project.defaults
    rules = project.remote_rules()
    filters = sha(
        encode(
            [
                rules[k]
                for k in (
                    "index_extensions",
                    "protected",
                    "datasets",
                    "uploads",
                    "outputs",
                    "special",
                )
            ]
        ).encode()
    )
    desired = encode(
        {
            "roots": {k: v[:2] for k, v in sorted(defaults.items())},
            "filters": filters,
        }
    )

    def marker(c):
        row = c.execute("SELECT value FROM settings WHERE key='defaults'").fetchone()
        return row[0] if row else None

    with db.db() as c:
        if marker(c) == desired:
            return
    with db.write() as c:
        previous = marker(c)
        if previous == desired:
            return
        projects.verify(project)
        # V2.1 stored the constant "1". Preserve valid snapshots on first use.
        previous_filters = (
            json.loads(previous).get("filters")
            if previous not in (None, "1")
            else filters
        )
        rows = {r["workspace_id"]: r for r in c.execute("SELECT * FROM workspaces")}
        for name, old in rows.items():
            if old["policy"] == "custom":
                if name in defaults:
                    raise ValueError(
                        "Project group conflicts with custom workspace: " + name
                    )
                continue
            if name in defaults:
                root, kind, _ = defaults[name]
                if (old["root"], old["policy"]) == (root, kind) and (
                    kind != "code" or previous_filters == filters
                ):
                    continue
            elif old["policy"].startswith("retired:"):
                continue
            else:
                # Retain the row for historical file_changes references.
                root, kind = old["root"], "retired:" + old["policy"]
            c.execute("DELETE FROM file_index WHERE workspace_id=?", (name,))
            c.execute("DELETE FROM scan_state WHERE workspace_id=?", (name,))
            c.execute(
                """UPDATE workspaces SET root=?,policy=?,verified=NULL,
                         revision=revision+1,snapshot_version=snapshot_version+1 WHERE workspace_id=?""",
                (root, kind, name),
            )
        for name, (root, kind, opts) in defaults.items():
            if name not in rows:
                c.execute(
                    "INSERT INTO workspaces(workspace_id,root,policy,enabled,notify,rules) VALUES (?,?,?,1,1,?)",
                    (name, root, kind, encode(settings(opts, kind))),
                )
        c.execute("INSERT OR REPLACE INTO settings VALUES('defaults',?)", (desired,))


def listing(db, *, counts=True, key=None):
    ensure(db)
    entries = (
        "(SELECT count(*) FROM file_index f WHERE f.workspace_id=w.workspace_id) AS entries,"
        if counts
        else ""
    )
    target = " AND w.workspace_id=?" if key is not None else ""
    with db.db() as c:
        rows = c.execute(
            f"""SELECT w.*,{entries}
               (SELECT scan_status FROM scan_state s WHERE s.workspace_id=w.workspace_id ORDER BY started_at DESC LIMIT 1) AS last_scan,
               (SELECT cursor FROM scan_state s WHERE s.workspace_id=w.workspace_id AND s.snapshot_version=w.snapshot_version AND s.revision=w.revision AND s.scan_status!='complete' ORDER BY started_at DESC LIMIT 1) AS resume_cursor,
               (SELECT CASE WHEN json_extract(s.progress,'$.depth')=json_extract(w.rules,'$.max_depth') THEN s.scan_scope END FROM scan_state s WHERE s.workspace_id=w.workspace_id AND s.snapshot_version=w.snapshot_version AND s.revision=w.revision AND s.scan_status!='complete' ORDER BY started_at DESC LIMIT 1) AS resume_scope
               FROM workspaces w WHERE w.policy NOT LIKE 'retired:%'{target} ORDER BY workspace_id""",
            (key,) if key is not None else (),
        ).fetchall()
    return [
        dict(
            r,
            rules=json.loads(r["rules"]),
            stale=r["verified"] is None
            or time.time() - r["verified"] > 60
            or r["last_scan"] != "complete",
            complete=r["verified"] is not None and r["last_scan"] == "complete",
        )
        for r in rows
    ]


def workspace(db, key, enabled=True, *, counts=True):
    w = next(iter(listing(db, key=key, counts=counts)), None) if key else None
    if not w or (enabled and not w["enabled"]):
        raise ValueError("Unknown or inactive workspace")
    return w


def configure(db, key, root="", rules=None, enabled=None, notify=None, reset=False):
    if not re.fullmatch(r"[\w-]{1,64}", key):
        raise ValueError("Invalid workspace identifier")
    old = next((w for w in listing(db) if w["workspace_id"] == key), {})
    if enabled is None:
        enabled = bool(old.get("enabled", True))
    if notify is None:
        notify = bool(old.get("notify", True))
    if root:
        path(root)
    if (
        key in projects.current().defaults
        and root
        and root != projects.current().defaults[key][0]
    ):
        raise ValueError("Use a distinct name for custom roots")
    root = path(root or old.get("root", ""))
    kind = old.get("policy", "custom")
    if (
        root == "."
        and kind != "code"
        and not (rules or {}).get("max_depth", old.get("rules", {}).get("max_depth", 0))
        == 1
    ):
        raise ValueError("Use a named subdirectory for recursive indexing")
    opts = settings({**old.get("rules", {}), **(rules or {})}, kind)
    if kind == "top" and opts["max_depth"] > 1:
        raise ValueError("Use a separate dataset subset")
    if (
        kind == "custom"
        and any(inside(root, r) for r in projects.current().sources)
        and not old
        and "hash_small" not in (rules or {})
    ):
        opts["hash_small"] = True
    with db.write() as c:
        current = c.execute(
            "SELECT revision FROM workspaces WHERE workspace_id=?", (key,)
        ).fetchone()
        if (current[0] if current else None) != old.get("revision"):
            raise ValueError("Configuration changed. Retry.")
        c.execute(
            """INSERT INTO workspaces(workspace_id,root,policy,enabled,notify,rules)
         VALUES(?,?,?,?,?,?) ON CONFLICT(workspace_id) DO UPDATE SET root=excluded.root,enabled=excluded.enabled,
         notify=excluded.notify,rules=excluded.rules,revision=revision+1""",
            (key, root, kind, enabled, notify, encode(opts)),
        )
        if (
            reset
            or root != old.get("root")
            or any(
                old.get("rules", {}).get(k) != opts[k]
                for k in ("max_depth", "include", "exclude", "single")
            )
        ):
            c.execute("DELETE FROM file_index WHERE workspace_id=?", (key,))
            c.execute(
                "UPDATE workspaces SET verified=NULL,snapshot_version=snapshot_version+1 WHERE workspace_id=?",
                (key,),
            )
        c.execute(
            "DELETE FROM scan_state WHERE workspace_id=? AND scan_status!='complete'",
            (key,),
        )
    db.operation("workspace_configure", key, "enabled" if enabled else "disabled")
    return workspace(db, key, False)


def matching(db, name, *, counts=True):
    return sorted(
        (
            w
            for w in listing(db, counts=counts)
            if w["enabled"] and inside(name, w["root"])
        ),
        key=lambda w: -len(w["root"]),
    )


def notify_change(c, w, kind, name, scan, origin="", previous=None, summary=None):
    notify = (
        w["notify"]
        and not name.endswith((".log", ".part", ".tmp"))
        and origin not in ("sync", "transfer", "self")
    )
    c.execute(
        """INSERT INTO file_changes(workspace_id,kind,path,previous_path,created,scan_id,origin,notify,summary)
      VALUES(?,?,?,?,?,?,?,?,?)""",
        (
            w["workspace_id"],
            kind,
            name,
            previous,
            time.time(),
            scan,
            origin,
            notify,
            encode(summary) if summary else None,
        ),
    )


def signature(row):
    return [
        row[k]
        for k in ("file_type", "size", "mtime_ns", "ctime_ns", "device_id", "inode")
    ]


def store(c, db, w, item, scan, old=None, origin="", baseline=False):
    row = item["entry"]
    name = row[0]
    changed = not old or signature(old) != row[1:7]
    h = item.get("sha256") or (old["content_hash"] if not changed else None)
    new_struct = item.get("structure")
    if new_struct is None and old and (not changed or (h and h == old["content_hash"])):
        new_struct = json.loads(old["structure"] or "{}")
    now = time.time()
    if not baseline:
        if not old:
            notify_change(c, w, "ADDED", name, scan, origin)
        elif row[1] != old["file_type"] or (
            row[1] == "file"
            and (h != old["content_hash"] if h and old["content_hash"] else changed)
        ):
            info = None
            if new_struct and old["structure"] and not new_struct.get("parse_error"):
                prev = json.loads(old["structure"])
                if not prev.get("parse_error"):
                    info = differences(prev, new_struct)
            notify_change(c, w, "MODIFIED", name, scan, origin, summary=info)
    c.execute(
        """INSERT INTO file_index(server_id,workspace_id,relative_path,file_type,size,mtime_ns,ctime_ns,
     device_id,inode,content_hash,hash_algorithm,hash_status,last_seen_scan_id,last_verified_at,last_seen_at,structure)
     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(workspace_id,relative_path) DO UPDATE SET
     file_type=excluded.file_type,size=excluded.size,mtime_ns=excluded.mtime_ns,ctime_ns=excluded.ctime_ns,
     device_id=excluded.device_id,inode=excluded.inode,content_hash=excluded.content_hash,hash_algorithm=excluded.hash_algorithm,
     hash_status=excluded.hash_status,last_seen_scan_id=excluded.last_seen_scan_id,last_verified_at=excluded.last_verified_at,
     last_seen_at=excluded.last_seen_at,structure=excluded.structure""",
        (
            getattr(db.profile, "alias", ""),
            w["workspace_id"],
            name,
            *row[1:7],
            h,
            "sha256" if h else None,
            "verified" if h else "metadata",
            scan,
            now
            if item.get("sha256")
            else old["last_verified_at"]
            if old and h
            else None,
            now,
            encode(new_struct) if new_struct else None,
        ),
    )


def point(db, item, origin="", managed=False):
    points(db, [item], origin, managed)


def last_full_scan(c, key):
    """A full publication covers the file rows that existed at commit time."""
    row = c.execute(
        """SELECT w.verified,s.value FROM workspaces w
           JOIN settings s ON s.key='full_scan:' || w.workspace_id
           WHERE w.workspace_id=? AND w.verified IS NOT NULL""",
        (key,),
    ).fetchone()
    if row:
        scan, completed = json.loads(row["value"])
        if row["verified"] == completed:
            return scan, completed
    return None, None


def points(db, items, origin="", managed=False):
    """Record a bounded batch without marking any directory fresh."""
    if not items or db.profile and "INDEX" not in db.profile.permissions:
        return
    workspaces = sorted(listing(db, counts=False), key=lambda w: -len(w["root"]))
    accepted = []
    for item in items:
        name = path(item["entry"][0])
        for w in workspaces:
            if not w["enabled"] or not inside(name, w["root"]):
                continue
            rules = w["rules"]
            if w["policy"] == "managed" and not managed:
                continue
            if rules["single"] and name != w["root"]:
                continue
            if (
                len(PurePosixPath(name).relative_to(w["root"]).parts)
                > rules["max_depth"]
            ):
                continue
            if not remote_files.allowed(
                name, item["entry"][1] == "dir", w["policy"], rules
            ):
                continue
            accepted.append((w, name, item))
    if not accepted:
        return
    with db.write() as c:
        markers = {}
        for w, name, item in accepted:
            key = w["workspace_id"]
            if not c.execute(
                "SELECT 1 FROM workspaces WHERE workspace_id=? AND revision=? AND enabled=1",
                (key, w["revision"]),
            ).fetchone():
                continue
            old = c.execute(
                "SELECT * FROM file_index WHERE workspace_id=? AND relative_path=?",
                (key, name),
            ).fetchone()
            if (
                old
                and signature(old) == item["entry"][1:7]
                and (not item.get("sha256") or old["content_hash"] == item["sha256"])
                and (
                    not item.get("structure")
                    or old["structure"] == encode(item["structure"])
                )
            ):
                if key not in markers:
                    markers[key] = last_full_scan(c, key)
                scan_id, completed = markers[key]
                if not completed or (old["last_seen_at"] or 0) >= completed:
                    scan_id = old["last_seen_scan_id"]
                now = time.time()
                c.execute(
                    """UPDATE file_index SET last_seen_at=?,last_seen_scan_id=?,
                       last_verified_at=CASE WHEN ? THEN ? ELSE last_verified_at END WHERE id=?""",
                    (now, scan_id, bool(item.get("sha256")), now, old["id"]),
                )
                continue
            store(
                c,
                db,
                w,
                item,
                uuid.uuid4().hex,
                old,
                origin,
                baseline=not old and not origin and not w["verified"],
            )
            c.execute(
                "UPDATE workspaces SET snapshot_version=snapshot_version+1 WHERE workspace_id=?",
                (key,),
            )


def inspect_many(ssh, names, *, optional=False, include_content=True):
    """Read each distinct path in order. A 3 MiB response can be a prefix."""
    remaining = list(dict.fromkeys(names))
    start = 0
    while start < len(remaining):
        batch = remaining[start : start + (16 if optional else 100)]
        try:
            result = ssh.call(
                "inspect",
                paths=batch,
                **({} if include_content else {"include_content": False}),
            )
        except (FileNotFoundError, ValueError):
            if not optional:
                raise
            # A missing optional manifest must not hide the other paths.
            if len(batch) > 1:
                middle = len(batch) // 2
                yield from inspect_many(
                    ssh, batch[:middle], optional=True, include_content=include_content
                )
                yield from inspect_many(
                    ssh, batch[middle:], optional=True, include_content=include_content
                )
            start += len(batch)
            continue
        if not result or set(result) != set(batch[: len(result)]):
            raise ValueError("Invalid inspect response")
        for name in batch[: len(result)]:
            item = result[name]
            if "entry" in item and (not item["entry"] or item["entry"][0] != name):
                raise ValueError("Mismatched inspect path")
            yield name, item
        start += len(result)


def ingest(db, ssh, names, origin="", managed=False):
    items = [item for _, item in inspect_many(ssh, names, include_content=False)]
    points(db, items, origin, managed)


def populate(ssh, rows, old, w, force_hash):
    opts = w["rules"]
    pending = []
    items = {e[0]: {"entry": e} for e in rows}
    for e in rows:
        name = e[0]
        if e[1] != "file" or e[2] > opts["max_hash_size"]:
            continue
        if not (force_hash or opts["hash_small"]):
            continue
        prev = old.get(name)
        if (
            not force_hash
            and prev
            and signature(prev) == e[1:7]
            and prev["content_hash"]
            and (
                prev["structure"]
                or PurePosixPath(name).suffix.lower()
                not in {".py", ".yaml", ".yml", ".json"}
            )
        ):
            continue
        pending.append(name)
    while pending:
        part = ssh.call("inspect", paths=pending[:100], limit=opts["max_hash_size"])
        if not part:
            raise ValueError("Missing source batch")
        for p, d in part.items():
            if d["entry"] != items[p]["entry"]:
                raise ValueError("Unstable source metadata")
            data = base64.b64decode(d["content"], validate=True)
            if sha(data) != d["sha256"]:
                raise ValueError("Corrupt file response")
            items[p].update(sha256=d["sha256"], structure=parse(p, data))
            pending.remove(p)
    return items


def unchanged(old, name, item):
    return (
        name in old
        and "entry" in item
        and "sha256" not in item
        and signature(old[name]) == item["entry"][1:7]
    )


def commit(db, w, scan, root, old, scope_depth, origin, owner, staged):
    key = w["workspace_id"]
    with db.write() as c:
        current = c.execute(
            "SELECT * FROM workspaces WHERE workspace_id=?", (key,)
        ).fetchone()
        if (
            current["revision"] != w["revision"]
            or current["snapshot_version"] != w["snapshot_version"]
        ):
            raise ValueError("Workspace changed during scan")
        if not c.execute(
            "SELECT 1 FROM scan_state WHERE scan_id=? AND scan_status='running' AND started_at=?",
            (scan, owner),
        ).fetchone():
            raise ValueError("Scan was superseded")
        full = root == w["root"] and scope_depth == w["rules"]["max_depth"]
        data = {n: v for n, v in staged.items() if "entry" in v}
        shared = full and w["policy"] != "managed"
        baseline = not w["verified"]

        def covered(n):
            return (
                inside(n, root)
                and len(PurePosixPath(n).relative_to(root).parts) <= scope_depth
            )

        removed = {n for n in old if n not in data and covered(n)}
        if w["policy"] == "managed":
            removed = {n for n in removed if n in staged and "missing" in staged[n]}
        added = set(data) - old.keys()
        renamed = {}
        byhash = collections.defaultdict(list)
        for n in removed:
            r = old[n]
            if r["content_hash"] and r["file_type"] == "file":
                byhash[(r["device_id"], r["inode"], r["content_hash"])].append(n)
        for n in added:
            r = data[n]["entry"]
            candidates = byhash.get((r[5], r[6], data[n].get("sha256")), [])
            if r[7] == 1 and len(candidates) == 1:
                renamed[n] = candidates[0]
        for n in removed:
            if not baseline and n not in renamed.values():
                notify_change(c, w, "DELETED", n, scan, origin)
            c.execute(
                "DELETE FROM file_index WHERE workspace_id=? AND relative_path=?",
                (key, n),
            )
        for name, item in data.items():
            if unchanged(old, name, item):
                # Equal clock ticks cannot order the previous observation
                # against the shared marker. Stamp only ambiguous rows directly.
                if not shared or (old[name]["last_seen_at"] or 0) >= owner:
                    c.execute(
                        "UPDATE file_index SET last_seen_scan_id=?,last_seen_at=? WHERE id=?",
                        (scan, time.time(), old[name]["id"]),
                    )
                continue
            if not baseline and name in renamed:
                notify_change(c, w, "RENAMED", name, scan, origin, renamed[name])
            store(
                c, db, w, item, scan, old.get(name), origin, baseline or name in renamed
            )
        now = time.time()
        if shared:
            c.execute(
                "INSERT OR REPLACE INTO settings VALUES(?,?)",
                ("full_scan:" + key, encode([scan, now])),
            )
        c.execute(
            "UPDATE workspaces SET snapshot_version=snapshot_version+1,verified=CASE WHEN ? THEN ? ELSE verified END WHERE workspace_id=?",
            (full, now, key),
        )
        c.execute(
            "UPDATE scan_state SET scan_status='complete',completed_at=?,cursor=NULL,progress=NULL,snapshot_version=?,scanned_count=? WHERE scan_id=?",
            (now, w["snapshot_version"] + 1, len(staged), scan),
        )
        c.execute("DELETE FROM staging WHERE scan_id=?", (scan,))
        count = c.execute(
            "SELECT COUNT(*) FROM file_changes WHERE scan_id=?", (scan,)
        ).fetchone()[0]
        if w["snapshot_version"] % 50 == 0:
            schema.prune(c)
    return {
        "workspace_id": key,
        "scan_id": scan,
        "complete": True,
        "scanned": len(staged),
        "changes": count,
        "snapshot_version": w["snapshot_version"] + 1,
        "source": "live",
        "verified": now,
        **({"scope": "registered files only"} if w["policy"] == "managed" else {}),
    }


def scope_filter(key, root):
    condition = "workspace_id=?"
    args = [key]
    if root and root != ".":
        condition += " AND (relative_path=? OR (relative_path>=? AND relative_path<?))"
        args.extend((root, root + "/", root + "0"))
    return condition, args


COLUMNS = {
    "all": "*",
    "names": "relative_path,file_type",
    "search": "relative_path,structure",
    "detail": (
        "relative_path,file_type,size,mtime_ns,ctime_ns,device_id,inode,"
        "content_hash,hash_algorithm,hash_status,last_seen_scan_id,last_verified_at,last_seen_at"
    ),
}


def scoped_rows(c, key, root, view="all"):
    """Binary ranges keep underscore, percent and filename case literal."""
    columns = COLUMNS[view]
    condition, args = scope_filter(key, root)
    return c.execute(
        f"SELECT {columns} FROM file_index WHERE {condition} ORDER BY relative_path",
        args,
    )


def refresh(db, ssh, key, scope="", cursor="", hash_small=False, depth=None, origin=""):
    if db.profile:
        db.profile.require("INDEX")
    w = workspace(db, key)
    if db.profile and "READ" not in db.profile.permissions:
        if hash_small:
            db.profile.require("READ")
        w["rules"]["hash_small"] = False
    opts = w["rules"].copy()
    root = path(scope or w["root"])
    if not inside(root, w["root"]):
        raise ValueError("Path outside index scope")
    managed = w["policy"] == "managed"
    remaining = opts["max_depth"] - len(
        PurePosixPath(root).relative_to(w["root"]).parts
    )
    if remaining < 0 or opts["single"] and root != w["root"]:
        raise ValueError("Path outside configured depth")
    opts["max_depth"] = remaining if depth is None else min(depth, remaining)
    if (
        root != w["root"]
        and not remote_files.allowed(root, True, w["policy"], opts)
        and not remote_files.allowed(root, False, w["policy"], opts)
    ):
        raise ValueError("Excluded by workspace policy")
    key = w["workspace_id"]
    start = time.monotonic()
    now = time.time()
    with db.write() as c:
        count = c.execute(
            "SELECT COUNT(*) FROM scan_state WHERE workspace_id=? AND scan_status='running' AND started_at>?",
            (key, now - opts["max_scan_duration"] - 180),
        ).fetchone()[0]
        if count >= opts["max_concurrent_scans"]:
            raise ValueError("Scan already running")
        if cursor:
            row = c.execute(
                "SELECT * FROM scan_state WHERE workspace_id=? AND cursor=? AND scan_status IN ('partial','unknown','unstable','running')",
                (key, cursor),
            ).fetchone()
            if (
                not row
                or row["revision"] != w["revision"]
                or row["snapshot_version"] != w["snapshot_version"]
            ):
                raise ValueError("Expired scan cursor. Refresh again.")
            if (
                row["scan_status"] == "running"
                and row["started_at"] > now - opts["max_scan_duration"] - 180
            ):
                raise ValueError("Scan already running")
            scan = row["scan_id"]
            progress = json.loads(row["progress"])
            root = row["scan_scope"]
            opts["max_depth"] = progress["depth"]
            hash_small = progress["hash_small"]
            if hash_small and db.profile:
                db.profile.require("READ")
            if row["scan_status"] == "unstable":
                c.execute("DELETE FROM staging WHERE scan_id=?", (scan,))
                progress = {
                    "stack": [[root, 0, -1, None]],
                    "depth": opts["max_depth"],
                    "hash_small": hash_small,
                }
            c.execute(
                "UPDATE scan_state SET scan_status='running',started_at=?,progress=? WHERE scan_id=?",
                (now, encode(progress), scan),
            )
        else:
            scan = uuid.uuid4().hex
            progress = {
                "stack": [[root, 0, -1, None]],
                "depth": opts["max_depth"],
                "hash_small": hash_small,
            }
            c.execute(
                """INSERT INTO scan_state(scan_id,workspace_id,scan_scope,started_at,scan_status,cursor,snapshot_version,revision,progress)
            VALUES(?,?,?,?,'running',?,?,?,?)""",
                (
                    scan,
                    key,
                    root,
                    now,
                    scan,
                    w["snapshot_version"],
                    w["revision"],
                    encode(progress),
                ),
            )
        old = {r["relative_path"]: dict(r) for r in scoped_rows(c, key, root)}
    # Every persisted cursor still has a complete matching staging set.
    # Replay at most one buffer after an abrupt process exit.
    buffered = {}
    checkpoint = None

    def flush(c):
        if checkpoint is None:
            return
        c.executemany(
            "INSERT OR REPLACE INTO staging VALUES(?,?,?)",
            ((scan, n, encode(r)) for n, r in buffered.items()),
        )
        c.execute(
            "UPDATE scan_state SET progress=?,scanned_count=(SELECT count(*) FROM staging WHERE scan_id=?) WHERE scan_id=?",
            (checkpoint, scan, scan),
        )
        buffered.clear()

    state = "partial"
    count = seen = 0
    error = None
    try:
        if managed:
            names = managed_paths(db, w, root, old)
            digest = sha(encode(names).encode())
            if progress.setdefault("registered", digest) != digest:
                raise ValueError("Registered files changed during scan")
            if not names:
                progress["stack"] = []
        while (
            progress["stack"]
            and count < opts["max_files"]
            and seen < opts["max_directory_entries"]
        ):
            seconds = opts["max_scan_duration"] - (time.monotonic() - start)
            if seconds <= 0:
                break
            limit = min(1024, opts["max_files"] - count)
            if managed:
                start_at = progress.get("offset", 0)
                batch = names[
                    start_at : start_at
                    + min(limit, opts["max_directory_entries"] - seen)
                ]
                proof = ssh.call(
                    "tracked",
                    paths=batch,
                    max_response_size=opts["max_response_size"],
                    seconds=seconds,
                )
                items = populate(ssh, proof["rows"], old, w, hash_small)
                items.update(
                    {n: {"missing": parent} for n, parent in proof["missing"].items()}
                )
                if not items or set(items) != set(batch[: len(items)]):
                    raise ValueError("Incomplete registered-file response")
                progress["offset"] = start_at + len(items)
                if progress["offset"] == len(names):
                    progress["stack"] = []
                seen += len(items)
            else:
                page = ssh.call(
                    "scan",
                    root=root,
                    policy=w["policy"],
                    rules={
                        **opts,
                        "max_directory_entries": opts["max_directory_entries"] - seen,
                    },
                    stack=json.loads(encode(progress["stack"])),
                    limit=limit,
                    seconds=seconds,
                )
                if "unstable" in page:
                    raise ValueError("Unstable directory")
                items = populate(ssh, page["rows"], old, w, hash_small)
                if "missing" in page:
                    progress["missing"] = page["missing"]
                progress["stack"] = page["stack"]
                seen += page["seen"]
            count += len(items)
            buffered.update(items)
            checkpoint = encode(progress)
            if len(buffered) < 16384 and all(
                unchanged(old, n, r) for n, r in items.items()
            ):
                continue
            with db.write() as c:
                if not c.execute(
                    "SELECT 1 FROM scan_state WHERE scan_id=? AND scan_status='running' AND started_at=?",
                    (scan, now),
                ).fetchone():
                    raise ValueError("Scan no longer active")
                flush(c)
                checkpoint = None
        if not progress["stack"]:
            with db.db() as c:
                staged = {
                    r["path"]: json.loads(r["entry"])
                    for r in c.execute(
                        "SELECT path,entry FROM staging WHERE scan_id=?", (scan,)
                    )
                }
            staged.update(buffered)
            rows = [item.get("entry") or item["missing"] for item in staged.values()]
            if "missing" in progress:
                rows.append(progress["missing"])
            rows.sort(key=lambda r: r[1] == "dir")
            for i in range(0, len(rows), 1024):
                if not ssh.call("confirm", rows=rows[i : i + 1024]).get("stable"):
                    raise ValueError("Unstable entry")
            return commit(
                db, w, scan, root, old, opts["max_depth"], origin, now, staged
            )
    except (
        RuntimeError,
        ConnectionError,
        TimeoutError,
        OSError,
        ValueError,
        KeyError,
    ) as exc:
        state = (
            "unstable"
            if isinstance(exc, (ValueError, FileNotFoundError))
            and not str(exc).startswith("PermissionError:")
            else "unknown"
        )
        error = (
            "PermissionError"
            if str(exc).startswith("PermissionError:")
            else type(exc).__name__
        )
    with db.write() as c:
        held = c.execute(
            """UPDATE scan_state SET scan_status=?,error_summary=?,failed_count=failed_count+?,
          unstable_count=unstable_count+? WHERE scan_id=? AND started_at=? AND scan_status='running'""",
            (state, error, state == "unknown", state == "unstable", scan, now),
        )
        active = c.execute(
            "SELECT 1 FROM workspaces WHERE workspace_id=? AND revision=? AND snapshot_version=?",
            (key, w["revision"], w["snapshot_version"]),
        ).fetchone()
        if not active or not held.rowcount:
            return {
                "workspace_id": key,
                "scan_id": scan,
                "complete": False,
                "source": "live",
                "warning": "Workspace changed. Restart scan.",
                "has_more": False,
            }
        flush(c)
        if (
            error
            and not c.execute(
                "SELECT 1 FROM file_changes WHERE scan_id=? AND kind=?",
                (scan, state.upper()),
            ).fetchone()
        ):
            notify_change(c, w, state.upper(), root, scan, origin)
        schema.prune(c)
        partial = [
            r[0]
            for r in c.execute(
                "SELECT path FROM staging WHERE scan_id=? ORDER BY path LIMIT 10",
                (scan,),
            )
        ]
    return {
        "workspace_id": key,
        "scan_id": scan,
        "complete": False,
        "scanned": count,
        "partial": partial,
        "status": state,
        "error": error,
        "has_more": True,
        "next_cursor": scan,
        "snapshot_version": w["snapshot_version"],
        "source": "live",
        "warning": "Incomplete scan. Last valid snapshot retained. "
        + (
            "Check read permissions before resuming."
            if error == "PermissionError"
            else "Resume to rescan the unstable scope."
            if state == "unstable"
            else "Check the connection and resume with next_cursor."
            if state == "unknown"
            else "Continue workspace_refresh with next_cursor."
        ),
    }


def managed_paths(db, w, root, old):
    """Only journaled files. Never walk the surrounding experiment or dataset tree."""
    names = set(old)
    rules = w["rules"]
    with db.db() as c:
        names.update(r[0] for r in c.execute("SELECT path FROM experiment_artifacts"))
        for row in c.execute(
            "SELECT params FROM work WHERE kind='transfer' AND state='complete'"
        ):
            name = json.loads(row[0]).get("remote_path")
            if name:
                names.add(name)

    def selected(name):
        if not inside(name, root) or not inside(name, w["root"]):
            return False
        if rules["single"] and name != w["root"]:
            return False
        if len(PurePosixPath(name).relative_to(w["root"]).parts) > rules["max_depth"]:
            return False
        return remote_files.allowed(path(name), False, w["policy"], rules)

    return sorted(n for n in names if selected(n))


def change_filter(key, after, since):
    condition = " FROM file_changes WHERE seq>? AND created>=?"
    args = [after, since]
    if key:
        condition += " AND workspace_id=?"
        args.append(key)
    return condition, args


def changes(db, key="", after=0, since=0, *, limit=-1):
    condition, args = change_filter(key, after, since)
    with db.db() as c:
        return [
            dict(r)
            for r in c.execute(
                "SELECT *" + condition + " ORDER BY seq DESC LIMIT ?",
                [*args, limit],
            )
        ]


def watermark(db):
    with db.db() as c:
        return c.execute("SELECT coalesce(max(seq),0) FROM file_changes").fetchone()[0]


def alerts(db, session, through=None, reported=()):
    if through is None:
        through = watermark(db)
    if not through:
        return None
    with db.db() as c:
        seen = c.execute(
            "SELECT through FROM notification_state WHERE session=?", (session,)
        ).fetchone()
    if seen and seen[0] >= through:
        return None
    # A concurrent call may have delivered the same change since our read.
    with db.write() as c:
        row = c.execute(
            "SELECT through FROM notification_state WHERE session=?", (session,)
        ).fetchone()
        last = row[0] if row else 0
        end = through
        if end <= last:
            return None
        rows = c.execute(
            """SELECT kind,path,seq FROM file_changes WHERE seq>? AND seq<=? AND notify=1 ORDER BY
            CASE WHEN kind='DELETED' THEN 0 WHEN path LIKE '%.yml' OR path LIKE '%.yaml' OR path LIKE '%.pth' OR path LIKE '%.json' THEN 1 ELSE 2 END,seq DESC""",
            (last, end),
        ).fetchall()
        shown = set(reported)
        rows = [r for r in rows if r[2] not in shown]
        c.execute(
            "INSERT OR REPLACE INTO notification_state VALUES(?,?,?)",
            (session, end, time.time()),
        )
    if not rows:
        return None
    return {
        "through": end,
        "counts": dict(collections.Counter(r[0] for r in rows)),
        "paths": [r[1][:70] for r in rows[:3]],
    }
