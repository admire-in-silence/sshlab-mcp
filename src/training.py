"""Local submission journal and idempotent reconciliation. All launches use a reserved id."""

import hashlib
import json
import re
import time
import uuid
from pathlib import PurePosixPath

from ledger import check_id

TERMINAL = {"SUCCEEDED", "FAILED", "STOPPED"}


def digest(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True).encode()).hexdigest()


def task_state(result):
    rc = result.get("returncode")
    if result.get("state") == "finished" and type(rc) is int:
        return "SUCCEEDED" if rc == 0 else "STOPPED" if rc < 0 else "FAILED"
    if result.get("state") in ("running", "stop_requested"):
        return "RUNNING"
    return "UNKNOWN"


def observe(c, result):
    key = result["job_id"]
    state = task_state(result)
    now = time.time()
    previous = c.execute(
        "SELECT task_status FROM submissions WHERE remote_task_id=? AND task_status!='REUSED'",
        (key,),
    ).fetchone()
    if previous and previous[0] not in TERMINAL and previous[0] != state:
        c.execute(
            "INSERT INTO training_events(job_id,state,created) VALUES(?,?,?)",
            (key, state, now),
        )
    c.execute(
        """UPDATE submissions SET task_status=?,updated_at=? WHERE remote_task_id=?
       AND task_status NOT IN ('SUCCEEDED','FAILED','STOPPED','REUSED')""",
        (state, now, key),
    )
    c.execute(
        """UPDATE experiments SET experiment_status=?,completed_at=? WHERE training_task_id=?
       AND experiment_status NOT IN ('SUCCEEDED','FAILED','STOPPED')""",
        (state, now if state in TERMINAL else None, key),
    )


def reconcile(db, jobs):
    """Recheck only locally mutable submissions and experiments in live history."""
    if not jobs:
        return
    states = {job["job_id"]: task_state(job) for job in jobs}
    with db.db() as c:
        # One snapshot, including experiments recovered independently of a submission.
        candidates = c.execute("""
            SELECT remote_task_id, task_status FROM submissions
            WHERE task_status NOT IN ('SUCCEEDED','FAILED','STOPPED','REUSED')
            UNION ALL
            SELECT training_task_id, experiment_status FROM experiments
            WHERE experiment_status NOT IN ('SUCCEEDED','FAILED','STOPPED')
        """)
        pending = {
            key for key, state in candidates if key in states and states[key] != state
        }
    if pending:
        with db.write() as c:
            for job in jobs:
                if job["job_id"] in pending:
                    observe(c, job)


def config_arg(cwd, args, config, remote_root):
    if config:
        parsed = config_arg(cwd, args, "", remote_root)
        if parsed and parsed != config:
            raise ValueError("Configuration differs from command arguments")
        return config
    for i, token in enumerate(args):
        if token.split("=", 1)[0] in ("-opt", "--opt", "--config", "--cfg", "-c"):
            name = (
                token.split("=", 1)[1]
                if "=" in token
                else args[i + 1]
                if i + 1 < len(args)
                else ""
            )
            if name.endswith((".yaml", ".yml", ".json")):
                return (
                    name.removeprefix(remote_root + "/")
                    if name.startswith(remote_root + "/")
                    else (PurePosixPath(cwd) / name).as_posix()
                )
    return ""


def recover_remote(db, row, result):
    """Recover a task even when a client lost its local database. Never bind new inputs to an old run."""
    remote = result["job_id"]
    check_id(remote)
    if result.get("signature") != row["signature"]:
        raise ValueError("Remote submission belongs to different arguments")
    key = row["submission_id"]
    with db.write() as c:
        found = c.execute(
            "SELECT * FROM submissions WHERE submission_id=?", (remote,)
        ).fetchone()
        if found and found["signature"] != row["signature"]:
            raise ValueError("Conflicting task signature")
        original = row["experiment_id"]
        # Retain the unlaunched reservation for audit, without falsely linking its snapshot.
        c.execute(
            "UPDATE submissions SET task_status='REUSED',remote_task_id=?,updated_at=? WHERE submission_id=?",
            (remote, time.time(), key),
        )
        c.execute(
            "UPDATE experiments SET experiment_status='REUSED',training_task_id=NULL,completed_at=? WHERE experiment_id=?",
            (time.time(), original),
        )
        if found and remote != key:
            eid = found["experiment_id"]
        else:
            import experiments

            eid = result.get("experiment_id") or uuid.uuid4().hex
            check_id(eid)
            if c.execute(
                "SELECT 1 FROM experiments WHERE experiment_id=?", (eid,)
            ).fetchone():
                eid = uuid.uuid4().hex
            local = experiments.reserve(
                c, db.profile.alias, remote, name="Recovered " + remote
            )
            c.execute(
                "UPDATE experiments SET experiment_id=?,metadata=? WHERE experiment_id=?",
                (
                    eid,
                    json.dumps({"paths": [], "recovered_without_snapshot": True}),
                    local,
                ),
            )
            if remote == key:
                c.execute(
                    """UPDATE submissions SET experiment_id=?,task_status='UNKNOWN',script_hash=NULL,config_hash=NULL,git_commit=NULL,fingerprint=NULL
                    WHERE submission_id=?""",
                    (eid, key),
                )
            else:
                c.execute(
                    """INSERT INTO submissions(submission_id,server_id,experiment_id,script_path,working_directory,
                            command_arguments,gpu_config,task_status,remote_task_id,created_at,updated_at,signature,request)
                    VALUES(?,?,?,?,?,?,?,'UNKNOWN',?,?,?,?,?)""",
                    (
                        remote,
                        db.profile.alias,
                        eid,
                        row["script_path"],
                        row["working_directory"],
                        row["command_arguments"],
                        row["gpu_config"],
                        remote,
                        result.get("started", time.time()),
                        time.time(),
                        row["signature"],
                        row["request"],
                    ),
                )
        if not found or remote == key:
            c.execute(
                "UPDATE submissions SET request=? WHERE submission_id=?",
                (json.dumps(dict(json.loads(row["request"]), recovered=True)), remote),
            )
        observe(c, result)
        c.execute(
            "INSERT INTO recovery_records(kind,ref,created) VALUES('submission',?,?)",
            (remote, time.time()),
        )
    return dict(
        result,
        submission_id=remote,
        experiment_id=eid,
        recovered=True,
        warning="Found a previously registered task. Use the original client database for its immutable inputs.",
    )


def submit(
    db,
    ssh,
    script,
    args,
    cwd,
    gpus,
    *,
    submission_id="",
    allow_duplicate=False,
    experiment_id="",
    config_path="",
    dataset_manifest="",
    split="",
    seed=None,
    artifacts=None,
):
    import experiments

    if not re.fullmatch(r"[0-9]+(,[0-9]+)*", gpus) or len(gpus.split(",")) != len(
        set(gpus.split(","))
    ):
        raise ValueError("Select distinct GPU indices")
    if any(
        "\0" in a
        or re.match(
            r"(?i)^--?(password|token|api[_-]?key|secret|private[_-]?key)(=|$)", a
        )
        for a in args
    ):
        raise ValueError("Do not pass credentials or invalid arguments")
    config = config_arg(cwd, args, config_path, ssh.profile.root)
    req = {"script": script, "args": args, "cwd": cwd, "gpus": gpus}
    signature = digest(req)
    if submission_id:
        check_id(submission_id)
    now = time.time()
    with db.write() as c:
        existing = (
            c.execute(
                "SELECT * FROM submissions WHERE submission_id=?", (submission_id,)
            ).fetchone()
            if submission_id
            else None
        )
        if existing and existing["task_status"] == "REUSED":
            existing = c.execute(
                "SELECT * FROM submissions WHERE submission_id=?",
                (existing["remote_task_id"],),
            ).fetchone()
            if not existing:
                raise ValueError(
                    "Recovered submission unavailable. Verify original task first."
                )
        if existing and existing["signature"] != signature:
            raise ValueError("Submission ID already bound to different arguments")
        if not existing and not allow_duplicate:
            existing = c.execute(
                """SELECT * FROM submissions WHERE signature=? AND task_status IN
             ('PREPARED','STARTING','UNKNOWN','RUNNING') ORDER BY created_at DESC LIMIT 1""",
                (signature,),
            ).fetchone()
        if existing:
            previous = json.loads(existing["request"])
            if submission_id and (
                config
                and config != previous["config"]
                or dataset_manifest
                and dataset_manifest != previous["manifest"]
                or experiment_id
                and experiment_id != existing["experiment_id"]
            ):
                raise ValueError(
                    "Submission ID is bound to different experiment inputs"
                )
            key = existing["submission_id"]
            exp = existing["experiment_id"]
        else:
            key = submission_id or uuid.uuid4().hex
            exp = experiments.reserve(
                c,
                ssh.profile.alias,
                key,
                experiment_id,
                script,
                split,
                seed,
                artifacts or [],
            )
            c.execute(
                """INSERT INTO submissions(submission_id,server_id,experiment_id,script_path,
               config_path,working_directory,command_arguments,gpu_config,task_status,remote_task_id,
               created_at,updated_at,signature,request) VALUES(?,?,?,?,?,?,?,?,'PREPARED',?,?,?,?,?)""",
                (
                    key,
                    ssh.profile.alias,
                    exp,
                    script,
                    config,
                    cwd,
                    json.dumps(args),
                    gpus,
                    key,
                    now,
                    now,
                    signature,
                    json.dumps(dict(**req, manifest=dataset_manifest, config=config)),
                ),
            )
    recovered = False
    if existing:
        try:
            result = ssh.call("lookup", job_id=key)
        except (RuntimeError, OSError, ValueError):
            if existing["task_status"] == "PREPARED":
                return {
                    "state": "unknown",
                    "job_id": key,
                    "submission_id": key,
                    "experiment_id": exp,
                    "recovered": True,
                    "warning": "Preparation or lookup pending. Do not submit again.",
                }
            result = {"state": "unknown", "job_id": key}
        if result.get("state") != "absent" or existing["task_status"] in TERMINAL:
            if (
                result.get("job_id") != key
                or result.get("signature", signature) != signature
            ):
                raise ValueError("Unexpected job identity")
            with db.write() as c:
                observe(c, result)
            return dict(result, submission_id=key, experiment_id=exp, recovered=True)
        if existing["task_status"] in ("STARTING", "RUNNING", "UNKNOWN") and (
            existing["fingerprint"] or json.loads(existing["request"]).get("recovered")
        ):
            # Lost acknowledgement or cleared remote state. Do not spawn blindly.
            return {
                "state": "unknown",
                "job_id": key,
                "submission_id": key,
                "experiment_id": exp,
                "recovered": True,
                "warning": "No remote registration found. Check the original task before authorizing a new one.",
            }
        if existing["task_status"] == "PREPARED" and now - existing["updated_at"] < 120:
            return {
                "state": "unknown",
                "job_id": key,
                "submission_id": key,
                "experiment_id": exp,
                "recovered": True,
                "warning": "Submission preparation is in progress",
            }
        config = existing["config_path"]
        dataset_manifest = json.loads(existing["request"])["manifest"]
        recovered = True
    try:
        snapshot = experiments.capture(ssh, script, cwd, config, dataset_manifest, args)
        with db.write() as c:
            ok = c.execute(
                """UPDATE submissions SET task_status='STARTING',script_hash=?,config_hash=?,
              git_commit=?,fingerprint=?,updated_at=? WHERE submission_id=? AND task_status IN ('PREPARED','UNKNOWN')
              AND fingerprint IS NULL""",
                (
                    snapshot["script_hash"],
                    snapshot.get("config_hash"),
                    snapshot.get("git_commit"),
                    digest(
                        [
                            req,
                            snapshot["expected"],
                            snapshot.get("git_commit"),
                            snapshot["environment"],
                        ]
                    ),
                    time.time(),
                    key,
                ),
            ).rowcount
            if not ok:
                return {
                    "state": "unknown",
                    "job_id": key,
                    "submission_id": key,
                    "experiment_id": exp,
                    "recovered": True,
                }
            experiments.freeze(c, exp, snapshot, gpus)
        result = ssh.call(
            "start",
            **req,
            submission_id=key,
            expected=snapshot["expected"],
            signature=signature,
            experiment_id=exp,
            allow_duplicate=allow_duplicate,
        )
        if result.get("recovered") and (
            result.get("job_id") != key or result.get("experiment_id") != exp
        ):
            with db.db() as c:
                reservation = c.execute(
                    "SELECT * FROM submissions WHERE submission_id=?", (key,)
                ).fetchone()
            return recover_remote(db, reservation, result)
        if result["job_id"] != key:
            raise RuntimeError("Unexpected submission id")
    except (RuntimeError, OSError):
        with db.write() as c:
            observe(c, {"job_id": key, "state": "unknown"})
        return {
            "state": "unknown",
            "job_id": key,
            "submission_id": key,
            "experiment_id": exp,
            "warning": "SSH interrupted. Reconcile this submission ID before starting another job.",
        }
    except ValueError:
        with db.write() as c:
            # A rejected preflight cannot have launched. A remote failure during launch is ambiguous.
            c.execute(
                """UPDATE submissions SET task_status=CASE WHEN fingerprint IS NULL
             THEN 'FAILED' ELSE 'UNKNOWN' END,updated_at=? WHERE submission_id=? AND task_status IN ('PREPARED','STARTING')""",
                (time.time(), key),
            )
            c.execute(
                "UPDATE experiments SET experiment_status=(SELECT task_status FROM submissions WHERE submission_id=?) WHERE experiment_id=?",
                (key, exp),
            )
        with db.db() as c:
            pending = c.execute(
                "SELECT task_status FROM submissions WHERE submission_id=?", (key,)
            ).fetchone()[0]
        if pending == "UNKNOWN":
            return {
                "state": "unknown",
                "job_id": key,
                "submission_id": key,
                "experiment_id": exp,
                "warning": "Launch unconfirmed. Check the original ID and inputs before retrying.",
            }
        raise
    with db.write() as c:
        observe(c, result)
    return dict(
        result,
        submission_id=key,
        experiment_id=exp,
        recovered=recovered or result.get("recovered", False),
    )
