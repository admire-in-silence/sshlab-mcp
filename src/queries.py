"""Pure local queries and bounded, explicit read-through operations."""

import base64
import fnmatch
import hashlib
import json
import time
from pathlib import PurePosixPath

import indexing
import projects
import remote_files
import structure
from bounded import ByteCache
from ledger import for_profile
from responses import page, page_size, start_at, text_page, version, window


def database_identity(db):
    info = db.path.stat()
    return (
        db.profile.project.id,
        db.profile.project.version,
        db.profile.scope,
        str(db.path),
        info.st_dev,
        info.st_ino,
    )


def indexed(db, ssh, w, source, cursor, detail, options, read):
    key = w["workspace_id"]
    initial_revision = w["revision"]
    warning = {}
    actual = "cache"
    if not cursor and (
        source == "live" or (source == "auto" and (w["stale"] or not w["complete"]))
    ):
        continuation = (
            w["resume_cursor"]
            if source == "auto"
            and w["last_scan"] == "partial"
            and w["resume_scope"] == w["root"]
            else ""
        )
        scan = indexing.refresh(db, ssh, key, cursor=continuation or "")
        w = indexing.workspace(db, key, counts=False)
        if w["revision"] != initial_revision:
            raise ValueError("Workspace changed while reading. Restart the query.")
        if not scan["complete"]:
            warning = {
                "warning": "Incomplete refresh. Last snapshot only.",
                "refresh_cursor": scan.get("next_cursor"),
                "requested_source": source,
            }
            if source == "live":
                return dict(
                    **{"entries" if options[0] == "tree" else "hits": []},
                    total=0,
                    has_more=False,
                    truncated=False,
                    source="live",
                    workspace_id=key,
                    verified=w["verified"],
                    complete=False,
                    stale=True,
                    snapshot_version=w["snapshot_version"],
                    **{
                        **warning,
                        "warning": "Live refresh incomplete. Use cache explicitly or resume.",
                    },
                )
        else:
            actual = "live"
    meta = dict(
        source=actual,
        workspace_id=key,
        verified=w["verified"],
        complete=w["complete"] and not warning,
        stale=w["stale"] or bool(warning),
        snapshot_version=w["snapshot_version"],
        **warning,
    )
    with db.db() as c:
        c.execute("BEGIN")
        current = c.execute(
            "SELECT revision,snapshot_version,enabled FROM workspaces WHERE workspace_id=?",
            (key,),
        ).fetchone()
        if (
            not current
            or not current["enabled"]
            or current["revision"] != w["revision"]
            or current["snapshot_version"] != w["snapshot_version"]
        ):
            raise ValueError("Workspace changed while reading. Restart the query.")
        identity = (
            database_identity(db),
            key,
            w["revision"],
            w["snapshot_version"],
            w["verified"],
            source,
            detail,
            options,
        )
        token = structure.sha(structure.encode(identity).encode())
        return dict(read(c, token, meta), **meta)


def names_page(c, key, root, depth, listing, token, limit, cursor, detail):
    condition, args = indexing.scope_filter(key, root)
    condition += " AND length(relative_path)-length(replace(relative_path,'/','')) <= ?"
    args.append(depth + (root.count("/") if root != "." else -1))
    if listing:
        condition += " AND relative_path != ?"
        args.append(root)
    table = " FROM file_index WHERE " + condition
    total = c.execute("SELECT count(*)" + table, args).fetchone()[0]
    fields = "relative_path,file_type"
    if not listing and detail != "compact":
        # A point verification can advance timestamps without a new snapshot.
        stamps = hashlib.sha256(token.encode())
        for row in c.execute(
            "SELECT last_seen_at,last_verified_at" + table + " ORDER BY relative_path",
            args,
        ):
            stamps.update(repr(tuple(row)).encode())
        token = stamps.hexdigest()
        fields = indexing.COLUMNS["detail"]
        scan, completed = indexing.last_full_scan(c, key)

    def fetch(start, n):
        for r in c.execute(
            "SELECT " + fields + table + " ORDER BY relative_path LIMIT ? OFFSET ?",
            [*args, n, start],
        ):
            name = r["relative_path"]
            if listing:
                yield {"name": name.rsplit("/", 1)[-1], "type": r["file_type"]}
            elif detail == "compact":
                yield name + ("/" if r["file_type"] == "dir" else "")
            else:
                item = {k: v for k, v in dict(r).items() if v is not None}
                if completed and (item.get("last_seen_at") or 0) < completed:
                    item.update(last_seen_scan_id=scan, last_seen_at=completed)
                yield item

    return window(
        total,
        token[:16],
        fetch,
        "entries",
        limit,
        cursor,
        detail,
        30,
        2500 if listing else 2000,
    )


def tree(ssh, key, path, depth, source, detail_level, limit, cursor):
    db = for_profile(ssh.profile)
    w = indexing.workspace(db, key, counts=False)
    root = indexing.path(path or w["root"])
    if not indexing.inside(root, w["root"]) or not 1 <= depth <= 64:
        raise ValueError("Invalid root or depth")

    def read(c, token, meta):
        return names_page(
            c, key, root, depth, False, token, limit, cursor, detail_level
        )

    return indexed(
        db, ssh, w, source, cursor, detail_level, ("tree", root, depth), read
    )


_hits = ByteCache(16 * 1024**2, 16)
_BLOCK = 64


def hit_page(token, meta, build, limit, cursor, detail):
    """Only keep encoded result blocks. Rebuild after eviction or restart."""
    saved = _hits.get(token)
    if saved is not None:
        total, errors = json.loads(saved[0])
        if errors:
            meta["unparsed"] = errors

        def fetch(start, n):
            end = min(start + n, total)
            while start < end:
                block, pos = divmod(start, _BLOCK)
                rows = json.loads(saved[block + 1])
                yield from rows[pos : pos + end - start]
                start += len(rows) - pos

        return window(total, token[:16], fetch, "hits", limit, cursor, detail)

    # Count all matches for the API, retaining at most one requested window
    # plus encoded blocks. Very broad queries stay bounded even on cache miss.
    start = start_at(cursor, token[:16])
    end = start + page_size(limit, detail)
    wanted = []
    blocks = []
    block = []
    size = total = 0
    for hit in build():
        if start <= total < end:
            wanted.append(hit)
        total += 1
        if size <= _hits.capacity:
            block.append(hit)
            if len(block) == _BLOCK:
                encoded = structure.encode(block).encode()
                size += len(encoded)
                block = []
                if size <= _hits.capacity:
                    blocks.append(encoded)
                else:
                    blocks.clear()
    result = window(
        total, token[:16], lambda _, n: wanted[:n], "hits", limit, cursor, detail
    )
    if result["has_more"] and size <= _hits.capacity:
        if block:
            blocks.append(structure.encode(block).encode())
        header = structure.encode([total, meta.get("unparsed", 0)]).encode()
        _hits.put(token, (header, *blocks))
    return result


def search(ssh, key, query, kind, source, detail_level, limit, cursor, path=""):
    db = for_profile(ssh.profile)
    w = indexing.workspace(db, key, counts=False)
    root = indexing.path(path) if path else ""

    def read(c, token, meta):
        def build():
            errors = 0
            for row in indexing.scoped_rows(c, key, root, "search"):
                if not row["structure"]:
                    continue
                data = json.loads(row["structure"])
                if data.get("parse_error"):
                    errors += 1
                for item in structure.find(data, query, kind):
                    if detail_level == "compact":
                        item = {
                            k: v
                            for k, v in item.items()
                            if k not in ("calls", "doc", "arguments", "bases")
                        }
                    yield dict(path=row["relative_path"], **item)
            if errors:
                meta["unparsed"] = errors

        return hit_page(token, meta, build, limit, cursor, detail_level)

    return indexed(
        db, ssh, w, source, cursor, detail_level, ("search", root, query, kind), read
    )


def changes(db, key, after, since, detail, limit, cursor):
    condition, args = indexing.change_filter(key, after, since)
    with db.db() as c:
        c.execute("BEGIN")
        # This journal is append-only except for pruning the oldest records.
        stats = tuple(
            c.execute("SELECT count(*),min(seq),max(seq)" + condition, args).fetchone()
        )
        token = version(
            [
                "changes",
                database_identity(db),
                key,
                after,
                float(since),
                detail,
                stats,
            ]
        )
        fields = (
            "seq,workspace_id,kind,path,previous_path,created,scan_id,origin,notify"
        )
        if detail != "compact":
            fields += ",summary"

        def fetch(start, n):
            for row in c.execute(
                "SELECT " + fields + condition + " ORDER BY seq DESC LIMIT ? OFFSET ?",
                [*args, n, start],
            ):
                item = dict(row)
                if item.get("summary"):
                    item["summary"] = json.loads(item["summary"])
                yield item

        return window(stats[0], token, fetch, "changes", limit, cursor, detail)


def read_files(ssh, paths, *, analyze=False, origin=""):
    names = [indexing.path(p) for p in paths]
    files, items = {}, []
    for name, item in indexing.inspect_many(ssh, names):
        if "content" not in item:
            raise ValueError("Use tail_bytes for large files")
        data = base64.b64decode(item.pop("content"), validate=True)
        if structure.sha(data) != item["sha256"]:
            raise ValueError("Invalid file digest")
        if analyze or any(
            indexing.inside(name, base) for base in projects.current().sources
        ):
            item["structure"] = structure.parse(name, data)
        items.append(item)
        files[name] = (data, item.get("structure"))
    if items:
        indexing.points(for_profile(ssh.profile), items, origin)
    return files


def read(ssh, path):
    return read_files(ssh, [path])[path][0]


def text(ssh, path, line, tail_bytes, limit, cursor, detail_level, symbol=""):
    if line < 1 or tail_bytes < 0:
        raise ValueError("Expected a positive line / nonnegative tail")
    if tail_bytes:
        row = ssh.call(
            "slices", path=indexing.path(path), offset=-1, size=min(65536, tail_bytes)
        )
        indexing.point(for_profile(ssh.profile), {"entry": row["entry"]})
        result = text_page(
            row["text"],
            "text",
            limit,
            cursor,
            detail_level,
            version([row["entry"], row["offset"]]),
        )
        return dict(result, offset=row["offset"], size=row["entry"][2])
    data, parsed = read_files(ssh, [path], analyze=bool(symbol))[path]
    lines = data.decode("utf-8-sig").splitlines(True)
    end = len(lines)
    if symbol:
        matches = [s for s in parsed.get("symbols", []) if s["name"] == symbol]
        if len(matches) != 1:
            raise ValueError("Choose a unique qualified symbol. Use search_symbols.")
        line, end = matches[0]["line"], matches[0]["end"]
    content = "".join(lines[line - 1 : end])
    h = structure.sha(data)
    result = text_page(
        content, "text", limit, cursor, detail_level, version([path, line, end, h])
    )
    start = int(cursor.partition(".")[2] or "0")
    first = line + content.count("\n", 0, start)
    return dict(result, sha256=h, lines=len(lines), line=first, end=end)


def compare(ssh, left, right, detail_level, limit, cursor, config=False):
    pair = read_files(ssh, [left, right], analyze=True)
    a, x = pair[left]
    b, y = pair[right]
    result = structure.compare(a, b, left, right, parsed=(x, y))
    diff = result.pop("diff")
    changes = result.pop("changes")
    if config:
        return dict(
            result,
            **page(changes, "changes", limit, cursor, detail_level, source="live"),
        )
    return dict(
        result,
        changes=changes[:10],
        change_count=len(changes),
        **text_page(diff, "diff", limit, cursor, detail_level),
    )


def listing(ssh, path, source, detail_level, limit, cursor):
    db = for_profile(ssh.profile)
    path = indexing.path(path)
    w = next(iter(indexing.matching(db, path, counts=False)), None)
    if source == "cache":
        if not w:
            raise ValueError("Unindexed path. Request live directory listing.")

        def read(c, token, meta):
            return names_page(
                c, w["workspace_id"], path, 1, True, token, limit, cursor, detail_level
            )

        return indexed(
            db, ssh, w, source, cursor, detail_level, ("directory", path), read
        )
    data = ssh.call(
        "list", path=path, detail_level=detail_level, limit=limit, cursor=cursor
    )
    if (
        not cursor
        and w
        and w["policy"] != "managed"
        and "INDEX" in ssh.profile.permissions
        and len(PurePosixPath(path).relative_to(w["root"]).parts)
        < w["rules"]["max_depth"]
        and remote_files.allowed(path, True, w["policy"], w["rules"])
    ):
        scan = indexing.refresh(db, ssh, w["workspace_id"], scope=path, depth=1)
        if not scan["complete"]:
            data.update(
                refresh_cursor=scan.get("next_cursor"),
                warning="Live listing only. Index update incomplete.",
            )
    return data


def search_files(ssh, path, pattern, needle, source, detail_level, limit, cursor):
    path = indexing.path(path)
    db = for_profile(ssh.profile)
    w = next(iter(indexing.matching(db, path, counts=False)), None)
    if (
        w
        and (w["policy"] != "managed" or source == "cache")
        and not needle
        and "INDEX" in ssh.profile.permissions
    ):

        def read(c, token, meta):
            def build():
                # Plain basename patterns have the same case-sensitive semantics
                # without constructing a PurePosixPath for every indexed file.
                simple = pattern not in ("", ".", "..") and "/" not in pattern
                for row in indexing.scoped_rows(c, w["workspace_id"], path, "names"):
                    name = row["relative_path"]
                    if row["file_type"] != "file":
                        continue
                    if (
                        fnmatch.fnmatchcase(name.rsplit("/", 1)[-1], pattern)
                        if simple
                        else PurePosixPath(name).match(pattern)
                    ):
                        yield name

            return hit_page(token, meta, build, limit, cursor, detail_level)

        return indexed(
            db, ssh, w, source, cursor, detail_level, ("names", path, pattern), read
        )
    if source == "cache":
        raise ValueError(
            "Literal text requires live access. Use indexed symbol or configuration search."
        )
    return ssh.call(
        "search",
        path=path,
        pattern=pattern,
        needle=needle,
        detail_level=detail_level,
        limit=limit,
        cursor=cursor,
    )


def health(ssh, source):
    db = for_profile(ssh.profile)
    if source == "live":
        item = ssh.call("health")
        checked = time.time()
        with db.write() as c:
            c.execute(
                "UPDATE servers SET health=?,checked=?",
                (structure.encode(item), checked),
            )
    else:
        with db.db() as c:
            r = c.execute("SELECT health,checked FROM servers").fetchone()
        item = json.loads(r["health"] or "{}")
        checked = r["checked"]
    listing = indexing.listing(db)
    return dict(
        item,
        server_id=ssh.profile.alias,
        source="live" if source == "live" else "cache",
        checked_at=checked,
        stale=not checked or time.time() - checked > 60,
        indexed=sum(r["entries"] for r in listing),
        workspaces={r["workspace_id"]: r["entries"] for r in listing if r["enabled"]},
    )
