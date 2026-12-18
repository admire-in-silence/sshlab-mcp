"""Per-server experiment registry. Immutable, compressed inputs belong to a single submission."""

import base64
import json
import math
import re
import time
import uuid
import zlib
from pathlib import PurePosixPath

import indexing
import projects
from ledger import check_id
from structure import differences, encode, parse, sha


def path_check(path):
    p = PurePosixPath(path)
    if (
        not p.parts
        or p.as_posix() != path
        or p.is_absolute()
        or any(x.startswith(".") for x in p.parts)
        or ":" in path
        or "\\" in path
        or not path.startswith(projects.paths((*projects.current().outputs, "logs")))
    ):
        raise ValueError("Select experiment output inside the workspace")
    return path


def reserve(c, server, key="", eid="", name="", split="", seed=None, artifacts=None):
    for path in artifacts or []:
        path_check(path)
    if eid:
        check_id(eid)
        old = record(c, eid)
        if old["training_task_id"] or old["experiment_status"] != "DRAFT":
            raise ValueError("Experiment already has a submission")
        info = json.loads(old["metadata"])
        if artifacts:
            info["paths"] = artifacts
        if split:
            info["split"] = split
        c.execute(
            "UPDATE experiments SET training_task_id=?,random_seed=COALESCE(?,random_seed),metadata=?,experiment_status='PREPARED' WHERE experiment_id=?",
            (key, seed, encode(info), eid),
        )
    else:
        eid = uuid.uuid4().hex
        c.execute(
            """INSERT INTO experiments(experiment_id,server_id,experiment_name,project_name,random_seed,
              training_task_id,experiment_status,created_at,metadata) VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                eid,
                server,
                name or eid,
                projects.current().name,
                seed,
                key or None,
                "PREPARED" if key else "DRAFT",
                time.time(),
                encode({"paths": artifacts or [], "split": split}),
            ),
        )
    return eid


def record(c, key):
    check_id(key)
    row = c.execute(
        "SELECT * FROM experiments WHERE experiment_id=?", (key,)
    ).fetchone()
    if not row:
        raise ValueError("Experiment not found")
    return dict(row)


def capture(ssh, script, cwd, config, manifest, args):
    if config and not config.endswith((".yaml", ".yml", ".json")):
        raise ValueError("Expected YAML or JSON configuration")
    if manifest and not manifest.endswith(
        (".txt", ".csv", ".json", ".tsv", ".lst", ".yaml", ".yml")
    ):
        raise ValueError("Expected dataset manifest")
    meta = ssh.call("snapshot", script=script, config=config, manifest=manifest)
    names = meta["paths"][:]
    blob = {}
    expected = {}
    for path, item in indexing.inspect_many(ssh, names):
        data = base64.b64decode(item["content"], validate=True)
        digest = sha(data)
        if digest != item["sha256"]:
            raise ValueError("Source snapshot checksum mismatch")
        expected[path] = digest
        blob[path] = data
    conf = parse(config, blob[config]) if config else {}
    fields = {r["key"]: r["value"] for r in conf.get("fields", [])}
    manifests = {}
    if manifest:
        manifests[manifest] = expected[manifest]
    else:
        # Only accept clearly declared small manifests inside the workspace.
        candidates = []
        for key, value in fields.items():
            if not key.startswith("datasets.") or not key.endswith(
                (".meta_info_file", ".manifest", ".split_file", ".dataset_manifest")
            ):
                continue
            relative = (
                value.removeprefix(ssh.profile.root + "/")
                if value.startswith(ssh.profile.root + "/")
                else (PurePosixPath(cwd) / value).as_posix()
            )
            p = PurePosixPath(relative)
            if (
                p.is_absolute()
                or any(part.startswith(".") for part in p.parts)
                or p.suffix.lower()
                not in {".txt", ".csv", ".json", ".tsv", ".lst", ".yaml", ".yml"}
            ):
                continue
            candidates.append(relative)
        for relative, item in indexing.inspect_many(ssh, candidates, optional=True):
            if "content" not in item:
                continue
            payload = base64.b64decode(item["content"], validate=True)
            if sha(payload) != item["sha256"]:
                raise ValueError("Manifest changed")
            blob[relative] = payload
            expected[relative] = manifests[relative] = item["sha256"]
            if len(manifests) >= 16:
                break
        if len(manifests) == 1:
            manifest = next(iter(manifests))
    if sum(map(len, blob.values())) > 64 * 1024**2:
        raise ValueError("Snapshot exceeds 64 MiB")
    run = fields.get("name", "")
    if "--debug" in args and not run.startswith("debug_"):
        run = "debug_" + run
    auto = []
    if (
        projects.current().train_entry
        and script == projects.current().train_entry
        and re.fullmatch(r"[\w.-]+", run)
        and not run.startswith(".")
        and "--force_yml" not in args
    ):
        base = f"{projects.current().experiments}/{run}"
        auto = [base, base + "/models", base + "/training_states"]
    return {
        "expected": expected,
        "blob": blob,
        "script_hash": expected[script],
        "config": config,
        "config_hash": expected.get(config),
        "code_hash": sha(
            encode(
                sorted(
                    (p, h)
                    for p, h in expected.items()
                    if p != config and p not in manifests
                )
            ).encode()
        ),
        "manifest": manifest,
        "manifest_files": manifests,
        "manifest_hash": (
            sha(encode(sorted(manifests.items())).encode())
            if len(manifests) > 1
            else expected.get(manifest)
        ),
        "git_commit": meta.get("git_commit"),
        "environment": meta["environment"],
        "seed": fields.get("manual_seed"),
        "auto": auto,
        "captured_at": time.time(),
        "datasets": {
            k: v
            for k, v in fields.items()
            if k.startswith("datasets.")
            and ("dataroot" in k or k.endswith((".name", ".meta_info_file")))
        },
    }


def freeze(c, eid, snapshot, gpus):
    s = snapshot
    row = record(c, eid)
    info = json.loads(row["metadata"])
    info.update(
        {
            key: s[key]
            for key in (
                "config",
                "manifest",
                "manifest_files",
                "datasets",
                "captured_at",
            )
        }
    )
    info["paths"] = list(dict.fromkeys(info["paths"] + s["auto"]))
    for path, data in s["blob"].items():
        c.execute(
            "INSERT INTO experiment_configs VALUES(?,?,?,?)",
            (eid, path, s["expected"][path], zlib.compress(data)),
        )
    c.execute(
        """UPDATE experiments SET git_commit=?,code_hash=?,config_hash=?,dataset_manifest_hash=?,
        random_seed=COALESCE(random_seed,?),environment_info=?,experiment_status='STARTING',metadata=? WHERE experiment_id=?""",
        (
            s["git_commit"],
            s["code_hash"],
            s["config_hash"],
            s["manifest_hash"],
            s["seed"],
            encode(dict(s["environment"], gpus=gpus)),
            encode(info),
            eid,
        ),
    )


def metrics(c, job, values, source="output.log"):
    exp = c.execute(
        "SELECT experiment_id FROM experiments WHERE training_task_id=?", (job,)
    ).fetchone()
    if not values:
        return
    step = values.get("iter", -1)
    previous = c.execute(
        "SELECT metrics FROM training_metrics WHERE job_id=? AND step=?", (job, step)
    ).fetchone()
    merged = {**(json.loads(previous[0]) if previous else {}), **values}
    c.execute(
        "INSERT OR REPLACE INTO training_metrics VALUES (?,?,?,?)",
        (job, step, encode(merged), time.time()),
    )
    if not exp:
        return
    for k, v in values.items():
        if type(v) in (float, int) and k not in (
            "iter",
            "eta_seconds",
            "epoch",
            "total_iter",
        ):
            c.execute(
                "INSERT OR REPLACE INTO experiment_metrics VALUES(?,?,?,?,?,?)",
                (exp[0], k, v, step, source, time.time()),
            )


def collect(db, ssh, job, extra=None, verify_paths=None, *, incremental=False):
    with db.db() as c:
        row = c.execute(
            "SELECT * FROM experiments WHERE training_task_id=?", (job,)
        ).fetchone()
    if not row:
        return []
    info = json.loads(row["metadata"])
    paths = list(
        dict.fromkeys(path_check(p) for p in info["paths"] + (extra or []))
    ) + [ssh.profile.jobs + "/" + job + "/output.log"]
    entries = ssh.call("artifacts", paths=paths)
    known = {}
    if incremental:
        with db.db() as c:
            known = dict(
                c.execute(
                    "SELECT path,metadata FROM experiment_artifacts WHERE experiment_id=? AND sha256 IS NOT NULL",
                    (row["experiment_id"],),
                )
            )
    verified = {}
    if verify_paths:
        from transfers import checksum

        paths_by_name = {r[0]: r for r in entries}
        for p in dict.fromkeys(verify_paths):
            if p not in paths_by_name:
                raise ValueError("Select an existing, associated weight")
            record_row = paths_by_name[p]

            def endpoint(action, path=p, **q):
                return ssh.call("bulk", action=action, path=path, write=False, **q)

            stamp = endpoint("stat")["stamp"]
            if stamp != [int(record_row[5]), int(record_row[6]), *record_row[2:5]]:
                raise ValueError("Weight changed before verification")
            h = checksum(endpoint, stamp, stamp[2], "", lambda _: None)
            if endpoint("stat")["stamp"] != stamp:
                raise ValueError("Weight changed")
            verified[p] = (h, {})
    results = {
        entry[0]: entry
        for entry in entries
        if entry[0].endswith(".json")
        and entry[2] <= 2097152
        and known.get(entry[0]) != encode(entry)
    }
    for p, item in indexing.inspect_many(ssh, results):
        entry = results[p]
        if item["entry"] != entry:
            continue
        data = base64.b64decode(item["content"], validate=True)
        if sha(data) != item["sha256"]:
            raise ValueError("Evaluation changed")
        parsed = parse(p, data)
        vals = {}
        for f in parsed.get("fields", []):
            if re.search(r"(?:psnr|ssim|loss)", f["key"], re.IGNORECASE):
                try:
                    value = float(f["value"])
                    if math.isfinite(value):
                        vals[f["key"]] = value
                except ValueError:
                    pass
        verified[p] = (item["sha256"], vals)
    with db.write() as c:
        if extra:
            metadata = json.loads(record(c, row["experiment_id"])["metadata"])
            metadata["paths"] = list(dict.fromkeys(metadata["paths"] + extra))
            c.execute(
                "UPDATE experiments SET metadata=? WHERE experiment_id=?",
                (encode(metadata), row["experiment_id"]),
            )
        for item in entries:
            path = item[0]
            kind = (
                "checkpoint"
                if path.endswith((".pth", ".pt", ".state", ".ckpt", ".safetensors"))
                else "log"
                if path.endswith(".log")
                else "result"
            )
            h, values = verified.get(path, (None, {}))
            prior = c.execute(
                "SELECT * FROM experiment_artifacts WHERE experiment_id=? AND path=?",
                (row["experiment_id"], path),
            ).fetchone()
            if prior and prior["metadata"] != encode(item) and prior["sha256"]:
                # Preserve the verified first version and warn rather than silently reassign an experiment.
                c.execute(
                    "INSERT INTO operation_events(operation,ref,outcome,created) VALUES('artifact_changed',?,'refresh_required',?)",
                    (row["experiment_id"], time.time()),
                )
                continue
            if prior and prior["metadata"] == encode(item) and not h:
                h = prior["sha256"]
            c.execute(
                """INSERT INTO experiment_artifacts VALUES(?,?,?,?,?,?) ON CONFLICT(experiment_id,path)
              DO UPDATE SET sha256=excluded.sha256,metadata=excluded.metadata,recorded=excluded.recorded""",
                (row["experiment_id"], path, kind, h, encode(item), time.time()),
            )
            for k, v in values.items():
                c.execute(
                    "INSERT OR REPLACE INTO experiment_metrics VALUES(?,?,?,?,?,?)",
                    (row["experiment_id"], k, v, -1, path, time.time()),
                )
    return entries


def compare(c, left, right):
    a, b = record(c, left), record(c, right)

    def inputs(k):
        return {
            r["path"]: dict(r)
            for r in c.execute(
                "SELECT * FROM experiment_configs WHERE experiment_id=?", (k,)
            )
        }

    x, y = inputs(left), inputs(right)
    changes = [
        {"field": k, "before": a[k], "after": b[k]}
        for k in (
            "git_commit",
            "random_seed",
            "dataset_manifest_hash",
            "environment_info",
            "code_hash",
            "config_hash",
        )
        if a[k] != b[k]
    ]
    for name in sorted(set(x) | set(y)):
        if x.get(name, {}).get("sha256") != y.get(name, {}).get("sha256"):
            changes.append(
                {
                    "path": name,
                    "change": "added"
                    if name not in x
                    else "deleted"
                    if name not in y
                    else "modified",
                }
            )
    for k in ("split", "datasets", "manifest_files"):
        old = json.loads(a["metadata"]).get(k)
        new = json.loads(b["metadata"]).get(k)
        if old != new:
            changes.append({"field": k, "before": old, "after": new})

    def config(d, r):
        name = json.loads(r["metadata"]).get("config")
        return parse(name, zlib.decompress(d[name]["content"])) if name in d else {}

    changes.extend(differences(config(x, a), config(y, b)))
    return changes
