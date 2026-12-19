"""Bounded cached history queries. Counts, revisions and pages share a snapshot."""

import ledger
import schema
from responses import compact_job, compact_task, page, version, window


def _page(
    db,
    revisions,
    fields,
    table,
    order,
    args,
    convert,
    name,
    detail,
    limit,
    cursor,
    budget,
):
    with db.db() as c:
        c.execute("BEGIN")
        total = c.execute("SELECT count(*) FROM " + table, args).fetchone()[0]
        changes = [(key, schema.page_revision(c, key)) for key in revisions]
        token = version(
            [ledger.database_identity(db), name, detail, args, changes, total]
        )

        def fetch(start, n):
            sql = f"SELECT {fields} FROM {table} ORDER BY {order} LIMIT ? OFFSET ?"
            for row in c.execute(sql, (*args, n, start)):
                yield convert(row)

        return window(total, token, fetch, name, limit, cursor, detail, 5, budget)


def tasks(db, kind, key, detail, limit, cursor):
    budget = 1800 if kind == "watch" else 2300
    if key:
        row = compact_task(db.get(key, kind), detail)
        return page([row], "tasks", limit, cursor, detail, 5, budget)
    return _page(
        db,
        ("work:" + kind,),
        "*",
        "work WHERE kind=?",
        "active DESC, updated DESC, id",
        (kind,),
        lambda row: compact_task(ledger.unpack(row), detail),
        "tasks",
        detail,
        limit,
        cursor,
        budget,
    )


def jobs(db, alias, detail, limit, cursor):
    return _page(
        db,
        ("jobs",),
        "remote_task_id AS job_id,task_status AS state,experiment_id,submission_id,gpu_config AS gpus,created_at AS started",
        "submissions WHERE task_status!='REUSED'",
        "created_at DESC, submission_id",
        (),
        lambda row: compact_job(dict(row, server_id=alias), detail),
        "result",
        detail,
        limit,
        cursor,
        2000,
    )


def experiments(db, path, detail, limit, cursor):
    table = "experiments"
    if path:
        table += " WHERE experiment_id IN (SELECT experiment_id FROM experiment_artifacts WHERE path=?)"
    return _page(
        db,
        ("experiments", "artifacts") if path else ("experiments",),
        "experiment_id,experiment_name,training_task_id,experiment_status,created_at",
        table,
        "created_at DESC, experiment_id",
        (path,) if path else (),
        dict,
        "experiments",
        detail,
        limit,
        cursor,
        2500,
    )
