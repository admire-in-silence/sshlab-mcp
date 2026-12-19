"""Local and remote code synchronization with explicit preview validation."""

import base64
import difflib
import json
from pathlib import Path, PurePosixPath

import projects
import queries
import worker
from responses import text_page


def local(root, name):
    p = PurePosixPath(name)
    if (
        not p.parts
        or p.is_absolute()
        or any(c in name for c in "\\:\0")
        or any(
            part.startswith(".")
            or part.endswith((" ", "."))
            or Path(part).is_reserved()
            for part in p.parts
        )
    ):
        raise ValueError("Unsafe local path")
    dest = projects.current().local / root / p
    if dest.resolve() != dest or dest.is_symlink():
        raise ValueError("No local symlinks")
    return dest


def sync_paths(project, group, paths):
    if group not in project.groups:
        raise ValueError("Unknown sync group")
    if not 1 <= len(paths) <= 25:
        raise ValueError("Select 1 to 25 files")
    folder, remote = project.groups[group]
    pairs = {}
    for name in paths:
        p = PurePosixPath(name)
        if (
            p.as_posix() != name
            or p.suffix.lower() not in project.extensions
            or worker.restricted(projects.joined(remote, name))
            or projects.inside(projects.joined(folder, name), project.results)
        ):
            raise ValueError("Only relative code files")
        pairs[name] = local(folder, name)
    if len({n.casefold() for n in pairs}) != len(paths):
        raise ValueError("Duplicate path")
    return remote, pairs


def plan(ssh, group, paths, direction):
    project = projects.current()
    if direction not in ("push", "pull"):
        raise ValueError("Unknown sync direction")
    remote, selected = sync_paths(project, group, paths)
    pairs = {name: worker.current(file) for name, file in selected.items()}
    hashes = ssh.call("hash", paths=[projects.joined(remote, name) for name in pairs])
    rows = []
    for name, h in pairs.items():
        r = hashes[projects.joined(remote, name)]
        source, dest = (h, r) if direction == "push" else (r, h)
        if not source:
            raise ValueError("Missing source: " + name)
        action = "same" if source == dest else "replace" if dest else "create"
        rows.append({"name": name, "source": source, "dest": dest, "action": action})
    result = {
        "server_id": ssh.profile.alias,
        "group": group,
        "direction": direction,
        "files": rows,
    }
    result["preview"] = worker.digest(
        (
            ssh.profile.scope + project.version + json.dumps(result, sort_keys=True)
        ).encode()
    )
    return result


def diff(ssh, group, path, detail_level, limit, cursor):
    remote, paths = sync_paths(projects.current(), group, [path])
    left = worker.read_small(paths[path])
    reply = ssh.call("get", path=projects.joined(remote, path), source=True)
    right = base64.b64decode(reply["content"], validate=True)
    if worker.digest(right) != reply["sha256"]:
        raise ValueError("Checksum mismatch")
    a, b = [d.decode("utf-8-sig").replace("\r\n", "\n") for d in (left, right)]
    if max(len(a.splitlines()), len(b.splitlines())) > 20000:
        raise ValueError("Too many lines for inline diff")
    text = "".join(
        difflib.unified_diff(
            a.splitlines(True), b.splitlines(True), fromfile="local", tofile="remote"
        )
    )
    return {
        "identical": left == right,
        "same_normalized_text": a == b,
        **text_page(text, "diff", limit, cursor, detail_level),
    }


def apply(ssh, group, paths, preview, direction, replace):
    if group not in projects.current().groups:
        raise ValueError("Unknown group. Check project_list.")
    folder, remote = projects.current().groups[group]
    with ssh.lock:
        check = plan(ssh, group, paths, direction)
        if check["preview"] != preview:
            raise ValueError("Files changed. Preview again.")
        if not replace and any(row["action"] == "replace" for row in check["files"]):
            raise ValueError("Review differences before setting replace=true")
        done = []
        for row in check["files"]:
            if row["action"] == "same":
                continue
            path = local(folder, row["name"])
            name = projects.joined(remote, row["name"])
            try:
                if direction == "push":
                    data = worker.read_small(path)
                    if worker.digest(data) != row["source"]:
                        raise ValueError("Source changed")
                    written = ssh.call(
                        "put",
                        path=name,
                        expected=row["dest"],
                        content=base64.b64encode(data).decode(),
                    )
                else:
                    data = base64.b64decode(
                        ssh.call("get", path=name)["content"], validate=True
                    )
                    if worker.digest(data) != row["source"]:
                        raise ValueError("Source changed")
                    written = worker.atomic(path, data, row["dest"])
                if written != row["source"]:
                    raise ValueError("Checksum mismatch")
                done.append(name)
            except (OSError, ValueError, RuntimeError) as e:
                raise RuntimeError(
                    f"Verified {done}. Check {name} before retrying: {e}"
                ) from None
        result = {"verified": done, "unchanged": len(paths) - len(done)}
        try:
            queries.read_files(ssh, done, analyze=True, origin="sync")
        except Exception:  # noqa: BLE001 -- the verified sync result must survive an indexing failure
            result["warning"] = "Verified writes. Refresh local index."
        return result


def fetch_result(ssh, path):
    p = PurePosixPath(path)
    if not p.as_posix().startswith(
        projects.paths(projects.current().outputs)
    ) or p.suffix.lower() not in {
        ".json",
        ".csv",
        ".tsv",
        ".txt",
        ".log",
        ".png",
        ".jpg",
        ".webp",
    }:
        raise ValueError("Select one small result or figure")
    dest = local(projects.current().results + "/" + ssh.profile.scope, path)
    response = ssh.call("get", path=path)
    data = base64.b64decode(response["content"], validate=True)
    if worker.digest(data) != response["sha256"]:
        raise ValueError("Checksum mismatch")
    if worker.current(dest) != response["sha256"]:
        worker.atomic(dest, data, None)
    return {"path": str(dest), "sha256": worker.current(dest)}
