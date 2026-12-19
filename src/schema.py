"""Local schema, migration and serialized transactional writes."""

import os
import sqlite3
import threading
import time
from contextlib import closing, contextmanager, nullcontext

VERSION = 21
DDL = """
CREATE TABLE IF NOT EXISTS schema_version(version INTEGER PRIMARY KEY,installed REAL);
CREATE TABLE IF NOT EXISTS servers(scope TEXT PRIMARY KEY,server_id TEXT NOT NULL,host_key TEXT,health TEXT,checked REAL);
CREATE TABLE IF NOT EXISTS workspaces(
 workspace_id TEXT PRIMARY KEY,root TEXT NOT NULL,policy TEXT NOT NULL,enabled INTEGER NOT NULL,
 notify INTEGER NOT NULL,rules TEXT NOT NULL,revision INTEGER NOT NULL DEFAULT 0,
 snapshot_version INTEGER NOT NULL DEFAULT 0,verified REAL);
CREATE TABLE IF NOT EXISTS scan_state(
 scan_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL REFERENCES workspaces,scan_scope TEXT NOT NULL,
 started_at REAL,completed_at REAL,scan_status TEXT,scanned_count INTEGER DEFAULT 0,
 failed_count INTEGER DEFAULT 0,unstable_count INTEGER DEFAULT 0,cursor TEXT,error_summary TEXT,
 snapshot_version INTEGER,revision INTEGER,progress TEXT);
CREATE INDEX IF NOT EXISTS by_scan ON scan_state(workspace_id,started_at DESC);
CREATE TABLE IF NOT EXISTS staging(
 scan_id TEXT REFERENCES scan_state ON DELETE CASCADE,path TEXT,entry TEXT,PRIMARY KEY(scan_id,path));
CREATE TABLE IF NOT EXISTS file_index(
 id INTEGER PRIMARY KEY,server_id TEXT NOT NULL,workspace_id TEXT NOT NULL REFERENCES workspaces,
 relative_path TEXT NOT NULL,file_type TEXT NOT NULL,size INTEGER,mtime_ns INTEGER,ctime_ns INTEGER,
 device_id TEXT,inode TEXT,content_hash TEXT,hash_algorithm TEXT,hash_status TEXT,
 last_seen_scan_id TEXT,last_verified_at REAL,last_seen_at REAL,structure TEXT,
 UNIQUE(workspace_id,relative_path));
CREATE INDEX IF NOT EXISTS by_path ON file_index(relative_path);
CREATE TABLE IF NOT EXISTS file_changes(
 seq INTEGER PRIMARY KEY AUTOINCREMENT,workspace_id TEXT REFERENCES workspaces,kind TEXT,path TEXT,
 previous_path TEXT,created REAL,scan_id TEXT,origin TEXT,notify INTEGER,summary TEXT);
CREATE TABLE IF NOT EXISTS notification_state(session TEXT PRIMARY KEY,through INTEGER,updated REAL);
CREATE TABLE IF NOT EXISTS experiments(
 experiment_id TEXT PRIMARY KEY,server_id TEXT,experiment_name TEXT,project_name TEXT,git_commit TEXT,
 code_hash TEXT,config_hash TEXT,dataset_manifest_hash TEXT,random_seed TEXT,environment_info TEXT,
 training_task_id TEXT UNIQUE,experiment_status TEXT,created_at REAL,completed_at REAL,metadata TEXT);
CREATE TABLE IF NOT EXISTS experiment_configs(
 experiment_id TEXT REFERENCES experiments,path TEXT,sha256 TEXT,content BLOB,PRIMARY KEY(experiment_id,path));
CREATE TABLE IF NOT EXISTS experiment_artifacts(
 experiment_id TEXT REFERENCES experiments,path TEXT,kind TEXT,sha256 TEXT,metadata TEXT,recorded REAL,
 PRIMARY KEY(experiment_id,path));
CREATE TABLE IF NOT EXISTS experiment_metrics(
 experiment_id TEXT REFERENCES experiments,name TEXT,value REAL,step INTEGER,source TEXT,recorded REAL,
 PRIMARY KEY(experiment_id,name,step,source));
CREATE TABLE IF NOT EXISTS submissions(
 submission_id TEXT PRIMARY KEY,server_id TEXT,experiment_id TEXT REFERENCES experiments,script_path TEXT,
 script_hash TEXT,config_path TEXT,config_hash TEXT,git_commit TEXT,working_directory TEXT,command_arguments TEXT,
 gpu_config TEXT,task_status TEXT,remote_task_id TEXT,created_at REAL,updated_at REAL,
 signature TEXT,fingerprint TEXT,request TEXT);
CREATE INDEX IF NOT EXISTS by_signature ON submissions(signature,task_status);
CREATE TABLE IF NOT EXISTS training_metrics(job_id TEXT,step INTEGER,metrics TEXT,created REAL,PRIMARY KEY(job_id,step));
CREATE TABLE IF NOT EXISTS training_events(seq INTEGER PRIMARY KEY AUTOINCREMENT,job_id TEXT,state TEXT,created REAL);
CREATE TABLE IF NOT EXISTS transfers(
 transfer_id TEXT PRIMARY KEY REFERENCES work,server_id TEXT,source_path TEXT,target_path TEXT,
 file_size INTEGER,file_hash TEXT,chunk_size INTEGER,total_chunks INTEGER,completed_chunks INTEGER,
 transfer_status TEXT,retry_count INTEGER,created_at REAL,updated_at REAL);
CREATE TABLE IF NOT EXISTS transfer_chunks(
 transfer_id TEXT REFERENCES transfers,offset INTEGER,length INTEGER,sha256 TEXT,
 PRIMARY KEY(transfer_id,offset));
CREATE TABLE IF NOT EXISTS transfer_events(
 seq INTEGER PRIMARY KEY AUTOINCREMENT,transfer_id TEXT REFERENCES transfers,state TEXT,created REAL);
CREATE TABLE IF NOT EXISTS scheduler_jobs(
 id TEXT PRIMARY KEY REFERENCES work,kind TEXT,active INTEGER,due REAL,revision INTEGER);
CREATE TABLE IF NOT EXISTS operation_events(
 seq INTEGER PRIMARY KEY AUTOINCREMENT,operation TEXT,ref TEXT,outcome TEXT,created REAL);
CREATE TABLE IF NOT EXISTS recovery_records(
 seq INTEGER PRIMARY KEY AUTOINCREMENT,kind TEXT,ref TEXT,created REAL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT);
CREATE INDEX IF NOT EXISTS due_work ON work(kind,active,due);
"""
_queues = {}
_guard = threading.Lock()
LOOKUPS = {
    "by_delivery_seq": "events(delivery,seq)",
    "by_training_job_seq": "training_events(job_id,seq)",
    "by_transfer_seq": "transfer_events(transfer_id,seq)",
    "by_remote_task": "submissions(remote_task_id)",
    "by_work_history": "work(kind,active DESC,updated DESC,id)",
    "by_job_history": "submissions(created_at DESC,submission_id) WHERE task_status!='REUSED'",
    "by_experiment_history": "experiments(created_at DESC,experiment_id)",
    "by_artifact_path": "experiment_artifacts(path,experiment_id)",
    "by_job_state": "submissions(task_status)",
    "by_work_state": "work(kind,active,state)",
}


@contextmanager
def writer(path):
    """FIFO for local threads. BEGIN IMMEDIATE serializes with detached workers."""
    with _guard:
        cond, queue = _queues.setdefault(path, (threading.Condition(), []))
    ticket = object()
    with cond:
        queue.append(ticket)
        cond.wait_for(lambda: queue[0] is ticket)
    try:
        yield
    finally:
        with cond:
            queue.pop(0)
            cond.notify_all()


def connection(path):
    c = sqlite3.connect(path, timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA busy_timeout=15000")
    return c


def initialize(folder, base, profile, *, opened=None):
    path = folder / "tasks.sqlite3"
    resource = closing(connection(path)) if opened is None else nullcontext(opened)
    with resource as c:
        # A current database can serve readers while a detached task commits.
        # Recheck under the writer queue only when initialization is necessary.
        if (
            c.execute("PRAGMA user_version").fetchone()[0] == VERSION
            and server_registered(c, profile)
            and not missing_objects(c)
        ):
            return
        with writer(path):
            initialize_locked(c, path, folder, base, profile)


def server_registered(c, profile):
    if profile is None:
        return True
    rows = c.execute("SELECT scope,server_id FROM servers").fetchall()
    if not rows:
        return False
    if len(rows) != 1 or tuple(rows[0]) != (profile.scope, profile.alias):
        raise ValueError("Server identity mismatch")
    return True


def history_triggers():
    # Change the key in the writer's transaction, including writes by older v21
    # processes. Only fields visible in cached lists affect their cursors.
    watched = {
        "work": ("'work:' || {row}.kind", ""),
        "submissions": (
            "'jobs'",
            "submission_id,task_status,remote_task_id,gpu_config,created_at,experiment_id",
        ),
        "experiments": (
            "'experiments'",
            "experiment_id,experiment_name,training_task_id,experiment_status,created_at",
        ),
        "experiment_artifacts": ("'artifacts'", "experiment_id,path"),
        "file_index": (
            "'tree:' || {row}.workspace_id",
            "last_seen_at,last_verified_at,last_seen_scan_id",
        ),
    }
    for table, (key, fields) in watched.items():
        actions = (
            ("UPDATE",) if table == "file_index" else ("INSERT", "UPDATE", "DELETE")
        )
        for action in actions:
            name = f"history_{table}_{action.lower()}"
            row = "OLD" if action == "DELETE" else "NEW"
            condition = ""
            if action == "UPDATE" and fields:
                condition = " WHEN " + " OR ".join(
                    f"OLD.{field} IS NOT NEW.{field}" for field in fields.split(",")
                )
            yield (
                name,
                f"""CREATE TRIGGER IF NOT EXISTS {name} AFTER {action} ON {table}{condition}
                BEGIN INSERT INTO settings(key,value) VALUES ('page:' || {key.format(row=row)}, 1)
                ON CONFLICT(key) DO UPDATE SET value=value+1; END""",
            )


TRIGGERS = dict(history_triggers())


def missing_objects(c):
    return (LOOKUPS.keys() | TRIGGERS.keys()) - {
        row[0]
        for row in c.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('index','trigger')"
        )
    }


def page_revision(c, name):
    row = c.execute(
        "SELECT value FROM settings WHERE key=?", ("page:" + name,)
    ).fetchone()
    return row[0] if row else "0"


def initialize_locked(c, path, folder, base, profile):
    version = c.execute("PRAGMA user_version").fetchone()[0]
    if version > VERSION:
        raise ValueError("Newer database. Do not downgrade in place.")
    if version < VERSION:
        c.execute("pragma journal_mode=WAL")
        c.execute("BEGIN IMMEDIATE")
        with c:
            current = c.execute("pragma user_version").fetchone()[0]
            if current < VERSION:
                if c.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table'"
                ).fetchone():
                    target = folder / f"before-{VERSION}-{time.time_ns()}.sqlite3"
                    with (
                        closing(connection(path)) as src,
                        closing(connection(target)) as dst,
                    ):
                        src.backup(dst)
                        if dst.execute("pragma integrity_check").fetchone()[0] != "ok":
                            raise sqlite3.DatabaseError(
                                "Upgrade backup failed integrity check"
                            )
                    if profile is not None:
                        import profiles

                        if profiles.CONFIG.is_file():
                            profiles.load()
                            saved = profiles.CONFIG.parent / "backups"
                            saved.mkdir(exist_ok=True)
                            (saved / (target.stem + ".toml")).write_bytes(
                                profiles.CONFIG.read_bytes()
                            )
                for sql in (base + DDL).split(";"):
                    if sql.strip():
                        c.execute(sql)
                if "revision" not in {
                    r["name"] for r in c.execute("PRAGMA table_info(work)")
                }:
                    c.execute(
                        "ALTER TABLE work ADD COLUMN revision INTEGER NOT NULL DEFAULT 1"
                    )
                for row in c.execute("SELECT * FROM work").fetchall():
                    mirror(c, row["id"], profile, initial=True)
                c.execute(
                    "INSERT INTO schema_version VALUES(?,?)", (VERSION, time.time())
                )
                c.execute(f"pragma user_version={VERSION}")
                if c.execute("PRAGMA foreign_key_check").fetchone():
                    raise sqlite3.DatabaseError("Inconsistent foreign keys")
    if not server_registered(c, profile):
        with c:
            c.execute("BEGIN IMMEDIATE")
            c.execute(
                "INSERT INTO servers(scope,server_id) SELECT ?,? WHERE NOT EXISTS (SELECT 1 FROM servers)",
                (profile.scope, profile.alias),
            )
            if not server_registered(c, profile):
                raise ValueError("Server identity mismatch")
    # Additive objects preserve v21 clients. Only lock on the first upgrade.
    missing = missing_objects(c)
    if missing:
        with c:
            c.execute("BEGIN IMMEDIATE")
            for name in sorted(missing):
                if name in TRIGGERS:
                    c.execute(TRIGGERS[name])
                else:
                    c.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {LOOKUPS[name]}")


def mirror(c, key, profile, initial=False):
    import json

    r = c.execute("SELECT * FROM work WHERE id=?", (key,)).fetchone()
    c.execute(
        "INSERT OR REPLACE INTO scheduler_jobs VALUES (?,?,?,?,?)",
        (key, r["kind"], r["active"], r["due"], r["revision"]),
    )
    table = "training_events" if r["kind"] == "watch" else "transfer_events"
    field = "job_id" if r["kind"] == "watch" else "transfer_id"
    if table == "transfer_events":
        params, d = json.loads(r["params"]), json.loads(r["detail"])
        size = params.get("source", [0, 0, 0])[2]
        chunk = params.get("chunk_size", 1048576)
        a, b = params.get("local_path"), params.get("remote_path")
        if params.get("direction") == "pull":
            a, b = b, a
        c.execute(
            """INSERT INTO transfers VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
         ON CONFLICT(transfer_id) DO UPDATE SET transfer_status=excluded.transfer_status,
         completed_chunks=excluded.completed_chunks,retry_count=excluded.retry_count,
         file_hash=excluded.file_hash,updated_at=excluded.updated_at""",
            (
                key,
                getattr(profile, "alias", ""),
                a,
                b,
                size,
                d.get("sha256"),
                chunk,
                (size + chunk - 1) // chunk,
                (d.get("bytes", 0) + chunk - 1) // chunk,
                r["state"],
                d.get("retries", 0),
                r["updated"],
                r["updated"],
            ),
        )
    prev = c.execute(
        f"SELECT state FROM {table} WHERE {field}=? ORDER BY seq DESC LIMIT 1", (key,)
    ).fetchone()
    if initial or not prev or prev[0] != r["state"]:
        c.execute(
            f"INSERT INTO {table}({field},state,created) VALUES (?,?,?)",
            (key, r["state"], r["updated"]),
        )


def prune(c):
    """Age derivative history only. Keep tasks, snapshots and undelivered messages."""
    try:
        n = max(int(os.environ.get("SSHLAB_MCP_HISTORY_LIMIT", "20000")), 100)
    except ValueError:
        n = 20000
    for table in (
        "file_changes",
        "operation_events",
        "recovery_records",
        "training_events",
        "transfer_events",
    ):
        c.execute(
            f"DELETE FROM {table} WHERE seq <= (SELECT seq FROM {table} ORDER BY seq DESC LIMIT 1 OFFSET ?)",
            (n,),
        )
    c.execute(
        "DELETE FROM events WHERE delivery!='waiting' AND seq <= (SELECT seq FROM events ORDER BY seq DESC LIMIT 1 OFFSET ?)",
        (n,),
    )
    c.execute(
        "DELETE FROM notification_state WHERE updated<?", (time.time() - 30 * 86400,)
    )
    # Keep the latest outcome of each workspace and live cursors, never discard work/experiments.
    c.execute(
        """DELETE FROM scan_state WHERE scan_id IN (
        SELECT scan_id FROM scan_state WHERE scan_id NOT IN
        (SELECT (SELECT scan_id FROM scan_state x WHERE x.workspace_id=w.workspace_id ORDER BY started_at DESC LIMIT 1)
         FROM workspaces w WHERE EXISTS (SELECT 1 FROM scan_state x WHERE x.workspace_id=w.workspace_id))
        AND (scan_status!='running' OR started_at<?) ORDER BY started_at DESC LIMIT -1 OFFSET ?)""",
        (time.time() - 86400, n),
    )
    c.execute(
        """DELETE FROM scan_state WHERE scan_status!='complete' AND started_at<?""",
        (time.time() - 30 * 86400,),
    )
    c.execute("""DELETE FROM staging WHERE scan_id IN (SELECT s.scan_id FROM scan_state s JOIN workspaces w USING(workspace_id)
        WHERE s.scan_status!='running' AND s.snapshot_version<>w.snapshot_version)""")
    c.execute(
        "DELETE FROM training_metrics WHERE rowid IN (SELECT rowid FROM training_metrics ORDER BY created DESC LIMIT -1 OFFSET ?)",
        (n,),
    )
    c.execute(
        "DELETE FROM transfer_chunks WHERE transfer_id IN (SELECT transfer_id FROM transfers WHERE transfer_status='complete' AND updated_at<?)",
        (time.time() - 30 * 86400,),
    )
