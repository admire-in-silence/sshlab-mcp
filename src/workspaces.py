"""Validation and reconciliation of local workspace definitions."""

import json
import re
import time
from pathlib import PurePosixPath

import projects
from structure import encode, sha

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
