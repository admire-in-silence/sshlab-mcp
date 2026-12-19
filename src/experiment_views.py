"""Read and reconcile experiment details, inputs and artifacts."""

import json

import experiments
import indexing
import worker
from ledger import for_profile
from responses import page, text_page


def status(ssh, experiment_id, source, job_status):
    db = for_profile(ssh.profile)
    with db.db() as c:
        r = experiments.record(c, experiment_id)
    if source == "live" and r["training_task_id"]:
        job_status(r["training_task_id"], server_id=ssh.profile.alias)
        with db.db() as c:
            r = experiments.record(c, experiment_id)
    result = {
        k: v
        for k, v in r.items()
        if k
        in (
            "experiment_id",
            "experiment_name",
            "experiment_status",
            "training_task_id",
            "created_at",
            "completed_at",
        )
    }
    result["source"] = "live" if source == "live" and r["training_task_id"] else "cache"
    return result


def details(ssh, experiment_id, snapshot_path, detail_level, limit, cursor):
    import zlib

    db = for_profile(ssh.profile)
    with db.db() as c:
        r = experiments.record(c, experiment_id)
        if snapshot_path:
            item = c.execute(
                "SELECT * FROM experiment_configs WHERE experiment_id=? AND path=?",
                (experiment_id, snapshot_path),
            ).fetchone()
            if not item:
                raise ValueError("Snapshot not found")
            data = zlib.decompress(item["content"])
            if worker.digest(data) != item["sha256"]:
                raise ValueError("Snapshot damaged")
            return dict(
                sha256=item["sha256"],
                **text_page(
                    data.decode("utf-8-sig"),
                    "text",
                    limit,
                    cursor,
                    detail_level,
                    source="cache",
                ),
            )
        rows = [
            dict(a)
            for a in c.execute(
                "SELECT path,sha256 FROM experiment_configs WHERE experiment_id=? ORDER BY path",
                (experiment_id,),
            )
        ]
        job = c.execute(
            "SELECT submission_id,working_directory,script_path,command_arguments,gpu_config,fingerprint FROM submissions WHERE experiment_id=?",
            (experiment_id,),
        ).fetchone()
    for field in ("metadata", "environment_info"):
        if r[field]:
            r[field] = json.loads(r[field])
    if job:
        r["submission"] = dict(job)
    return dict(r, **page(rows, "sources", limit, cursor, detail_level, 5))


def compare(ssh, left, right, detail_level, limit, cursor):
    db = for_profile(ssh.profile)
    with db.db() as c:
        rows = experiments.compare(c, left, right)
    return page(rows, "differences", limit, cursor, detail_level)


def artifacts(
    ssh, experiment_id, source, paths, detail_level, limit, cursor, verify_paths
):
    db = for_profile(ssh.profile)
    with db.db() as c:
        r = experiments.record(c, experiment_id)
    if (paths or verify_paths) and (source != "live" or not r["training_task_id"]):
        raise ValueError(
            "Explicit artifact paths require source=live and a linked submission"
        )
    info = {}
    if source == "live" and r["training_task_id"]:
        entries = experiments.collect(
            db, ssh, r["training_task_id"], paths, verify_paths
        )
        indexing.points(db, [{"entry": e} for e in entries], "artifacts", True)
        current = {x[0]: x for x in entries}
        with db.db() as c:
            stale = [
                x["path"]
                for x in c.execute(
                    "SELECT path,metadata FROM experiment_artifacts WHERE experiment_id=?",
                    (experiment_id,),
                )
                if json.loads(x["metadata"]) != current.get(x["path"])
            ]
        if stale:
            info.update(
                warning="Changed or missing artifacts. Historical records retained.",
                unconfirmed=len(stale),
                examples=stale[:3],
            )
    with db.db() as c:
        rows = [
            {
                "path": x["path"],
                "kind": x["kind"],
                "sha256": x["sha256"],
                "size": json.loads(x["metadata"])[2],
            }
            for x in c.execute(
                "SELECT * FROM experiment_artifacts WHERE experiment_id=? ORDER BY path",
                (experiment_id,),
            )
        ]
    return dict(
        page(
            rows,
            "artifacts",
            limit,
            cursor,
            detail_level,
            source="live" if source == "live" and r["training_task_id"] else "cache",
        ),
        **info,
    )


def metrics(ssh, experiment_id, detail_level, limit, cursor):
    db = for_profile(ssh.profile)
    with db.db() as c:
        experiments.record(c, experiment_id)
        rows = [
            dict(r)
            for r in c.execute(
                "SELECT name,value,step,source,recorded FROM experiment_metrics WHERE experiment_id=? ORDER BY recorded DESC,name",
                (experiment_id,),
            )
        ]
    return page(rows, "metrics", limit, cursor, detail_level)
