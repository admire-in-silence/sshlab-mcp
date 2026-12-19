"""Local file changes and per-session delivery watermarks."""

import collections
import time

from structure import encode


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
