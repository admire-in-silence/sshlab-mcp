"""Local work queue and event journal. No prompts, credentials or raw logs stored."""

import json
import re
import time
from contextlib import ExitStack, closing, contextmanager
from contextvars import ContextVar

import projects
import schema
import timings


def home(profile):
    return projects.require(profile.project).state


def directory(profile):
    folder = home(profile) / "servers" / profile.scope
    if (
        folder.resolve() != folder
        or (folder / "tasks.sqlite3").resolve() != folder / "tasks.sqlite3"
    ):
        raise ValueError("Unexpected state path")
    return folder


SCHEMA = """
CREATE TABLE IF NOT EXISTS work(
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, params TEXT NOT NULL,
 active INTEGER NOT NULL, state TEXT NOT NULL, detail TEXT NOT NULL,
 due REAL NOT NULL, updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events(
 seq INTEGER PRIMARY KEY, id TEXT NOT NULL, name TEXT NOT NULL, title TEXT NOT NULL,
 message TEXT NOT NULL, created REAL NOT NULL, delivery TEXT NOT NULL DEFAULT 'waiting',
 UNIQUE(id,name)
);
"""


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


def check_id(key):
    if not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("Invalid job or transfer ID")


def unpack(row):
    r = dict(row)
    for k in ("params", "detail"):
        r[k] = json.loads(r[k])
    r["active"] = bool(r["active"])
    return r


_request = ContextVar("ledger_request", default=None)


@contextmanager
def request():
    """Bound to one synchronous executor call. Never share handles across requests."""
    with ExitStack() as resources:
        token = _request.set((resources, {}))
        try:
            yield
        finally:
            _request.reset(token)


def for_profile(profile):
    current = _request.get()
    if current is None:
        return Ledger(profile=profile)
    resources, handles = current
    key = profile.scope
    db = handles.get(key)
    if db is None or db.profile != profile:
        db = Ledger(profile=profile, resources=resources)
        handles[key] = db
    return db


class Ledger:
    @timings.stage("database_ms")
    def __init__(self, folder=None, *, profile=None, resources=None):
        if folder is None:
            if profile is None:
                from profiles import select

                profile = select()
            folder = directory(profile)
        self.profile = profile
        self.folder = folder
        folder.mkdir(exist_ok=True, parents=True)
        self.path = folder / "tasks.sqlite3"
        self._connection = None
        if resources is not None:
            self._connection = resources.enter_context(
                closing(schema.connection(self.path))
            )
        schema.initialize(folder, SCHEMA, profile, opened=self._connection)

    @contextmanager
    def db(self):
        with timings.stage("database_ms"), self._db() as db:
            yield db

    @contextmanager
    def _db(self):
        # Nested callers must not commit the surrounding transaction.
        if self._connection is None or self._connection.in_transaction:
            with closing(schema.connection(self.path)) as db, db:
                yield db
        else:
            with self._connection as db:
                yield db

    @contextmanager
    def write(self):
        with schema.writer(self.path), self.db() as c:
            c.execute("BEGIN IMMEDIATE")
            yield c

    def operation(self, name, ref, outcome):
        with self.write() as c:
            c.execute(
                "INSERT INTO operation_events(operation,ref,outcome,created) VALUES (?,?,?,?)",
                (name, ref, outcome, time.time()),
            )
            if c.execute("SELECT last_insert_rowid()").fetchone()[0] % 100 == 0:
                schema.prune(c)

    def integrity(self):
        with self.db() as c:
            return (
                c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                and not c.execute("PRAGMA foreign_key_check").fetchone()
            )

    def get(self, key, kind=None):
        check_id(key)
        with self.db() as db:
            row = db.execute("SELECT * FROM work WHERE id=?", (key,)).fetchone()
            if not row or (kind and row["kind"] != kind):
                raise ValueError("Task not found")
            return unpack(row)

    def rows(self, kind, *, active=False, ready=False, limit=50):
        sql = "SELECT * FROM work WHERE kind=?"
        args = [kind]
        if active or ready:
            sql += " AND active=1"
        if ready:
            sql += " AND due<=?"
            args.append(time.time())
        sql += (
            " ORDER BY active DESC, due ASC"
            if active or ready
            else " ORDER BY active DESC, updated DESC"
        )
        if limit:
            sql += " LIMIT ?"
            args.append(limit)
        with self.db() as db:
            return [unpack(r) for r in db.execute(sql, args)]

    def enqueue(self, key, kind, params, *, restart_complete=False):
        check_id(key)
        now = time.time()
        with self.write() as db:
            found = db.execute("SELECT * FROM work WHERE id=?", (key,)).fetchone()
            if found:
                r = unpack(found)
                if r["kind"] != kind or (kind == "transfer" and r["params"] != params):
                    raise ValueError("Task conflict")
                if r["active"] and params == r["params"]:
                    return r
                if r["state"] not in ("complete", "succeeded", "failed", "stopped") or (
                    restart_complete and r["state"] == "complete" and kind == "transfer"
                ):
                    detail = r["detail"]
                    if not r["active"]:
                        detail.pop("retries", None)
                        detail.pop("error", None)
                    if r["state"] == "complete":
                        detail = {}
                    db.execute(
                        "UPDATE work SET revision=revision+1,active=1,params=?,state=?,detail=?,due=?,updated=? WHERE id=?",
                        (
                            json.dumps(params),
                            r["state"] if r["active"] else "queued",
                            json.dumps(detail),
                            now,
                            now,
                            key,
                        ),
                    )
            else:
                db.execute(
                    "INSERT INTO work(id,kind,params,active,state,detail,due,updated) VALUES (?,?,?,1,'queued','{}',?,?)",
                    (key, kind, json.dumps(params), now, now),
                )
            schema.mirror(db, key, self.profile)
        return self.get(key)

    def suspend(self, key, kind):
        self.get(key, kind)
        with self.write() as db:
            if (
                db.execute("SELECT state FROM work WHERE id=?", (key,)).fetchone()[0]
                == "publishing"
            ):
                raise ValueError(
                    "File is being published. Check transfer_status before pausing."
                )
            db.execute(
                "UPDATE work SET revision=revision+1,active=0,state='paused',updated=? WHERE id=? AND active=1",
                (time.time(), key),
            )
            schema.mirror(db, key, self.profile)
        return self.get(key)

    def record(
        self,
        key,
        state,
        detail,
        *,
        delay=0,
        finish=False,
        event=None,
        revision=None,
        hook=None,
    ):
        now = time.time()
        with self.write() as db:
            changed = db.execute(
                "UPDATE work SET state=?,detail=?,due=?,updated=?,active=? WHERE id=? AND active=1 AND (? IS NULL OR revision=?)",
                (
                    state,
                    json.dumps(detail),
                    now + delay,
                    now,
                    int(not finish),
                    key,
                    revision,
                    revision,
                ),
            ).rowcount
            if changed:
                schema.mirror(db, key, self.profile)
                if hook:
                    hook(db)
            if changed and event:
                name, title, message = event
                if name == "complete" or (
                    name in ("offline", "unknown", "recovered")
                    and db.execute(
                        "SELECT 1 FROM events WHERE id=? AND name=?", (key, name)
                    ).fetchone()
                ):
                    name = f"{name}-{time.time_ns()}"
                db.execute(
                    "INSERT OR IGNORE INTO events(id,name,title,message,created) VALUES (?,?,?,?,?)",
                    (key, name, title, message, now),
                )
        return bool(changed)

    def events(self, waiting=False, job_id="", kind="", *, limit=50):
        clauses, args = [], []
        if waiting:
            clauses.append("events.delivery='waiting'")
        if job_id:
            clauses.append("events.id=?")
            args.append(job_id)
        if kind:
            clauses.append("work.kind=?")
            args.append(kind)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.db() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT events.*,work.kind FROM events JOIN work USING(id)"
                    + where
                    + " ORDER BY seq DESC LIMIT ?",
                    (*args, limit),
                )
            ]

    def since(self, seq, key=""):
        with self.db() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM events WHERE seq>? AND (?='' OR id=?) ORDER BY seq ASC LIMIT 200",
                    (seq, key, key),
                )
            ]

    def delivered(self, seq, delivery):
        with self.write() as db:
            db.execute("UPDATE events SET delivery=? WHERE seq=?", (delivery, seq))

    def waiting(self, kind):
        with self.db() as c:
            return (
                c.execute(
                    """SELECT 1 FROM events JOIN work USING(id)
                   WHERE events.delivery='waiting' AND work.kind=? LIMIT 1""",
                    (kind,),
                ).fetchone()
                is not None
            )

    def pending(self, kind):
        with self.db() as c:
            return (
                c.execute(
                    "SELECT 1 FROM work WHERE kind=? AND active=1 LIMIT 1", (kind,)
                ).fetchone()
                is not None
            )
