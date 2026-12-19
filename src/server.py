"""Codex MCP entry point, local only."""

from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

import background
import configuration
import experiment_views
import experiments
import history
import indexing
import profiles
import projects
import queries
import sync_files
import training
import transfers
import watch
from connections import check, session
from dispatch import registrar
from ledger import check_id, for_profile
from responses import (
    Detail,
    Source,
    compact_job,
    page,
)
from sync_files import plan

mcp = FastMCP(
    "sshlab_mcp",
    log_level="WARNING",
    instructions="Use project_list to resolve the local project. Bind project_id and server_id throughout an operation. Verify live workspace before authorized writes. Do not retry uncertain submissions blindly.",
)
tool = registrar(mcp)


@tool
def project_list(server_id: str = "") -> dict[str, Any]:
    """Show registered project IDs, detected project and relative mappings. Pass project_id to inspect a specific project. Local only."""
    p = projects.PROJECT.get()
    return projects.listing(p.id if p else "")


@tool
def server_list(server_id: str = "") -> dict[str, Any]:
    """List configured aliases and default server. Never returns login information or passwords."""
    return profiles.listing()


@tool
def config_status(server_id: str = "") -> dict[str, Any]:
    """Show local configuration paths, registered servers and projects, and whether the DSH path pointer exists. Local only."""
    return configuration.public_status()


@tool
def client_config(server_id: str = "") -> dict[str, Any]:
    """Return the stdio MCP command and client configuration snippets for this sshlab-mcp installation. Local only."""
    return configuration.client_config()


@tool
def project_add(
    new_project_id: str,
    local_root: str,
    remote_root: str,
    python: str,
    servers: list[str],
    name: str = "",
    primary: str = "src",
    local_code: str = ".",
    remote_code: str = "src",
    datasets: str = "",
    permissions: list[str] | None = None,
    server_id: str = "",
) -> dict[str, Any]:
    """Register a local project without SSH. Relative local_root uses the original client working directory. permissions adds to READ and INDEX."""
    return configuration.add_project(
        new_project_id,
        local_root,
        remote_root,
        python,
        servers,
        name,
        primary,
        local_code,
        remote_code,
        datasets,
        permissions,
    )


@tool
def server_add(
    alias: str,
    host: str,
    username: str,
    port: int = 22,
    name: str = "",
    permissions: list[str] | None = None,
    server_id: str = "",
) -> dict[str, Any]:
    """Register a server without exposing a password. The user must enter the SSH password locally with sshlab-mcp.sh passwd."""
    return configuration.add_server(alias, host, username, port, name, permissions)


@tool
def server_test(server_id: str) -> dict[str, Any]:
    """Verify a new SSH connection without switching or modifying the remote server."""
    return check(profiles.check_alias(server_id))


@tool
def server_switch(server_id: str) -> dict[str, Any]:
    """Verify and persist a new default server only when requested. Existing jobs stay bound."""
    return check(profiles.check_alias(server_id), switch=True)


@tool
def workspace_status(server_id: str = "", source: Source = "cache") -> dict[str, Any]:
    """Read local workspace health. Use live to check GPU, disk, Python and root."""
    return queries.health(session(server_id), source)


@tool
def workspace_list(
    server_id: str = "",
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
) -> dict:
    """List local index scopes. No network."""
    rows = indexing.listing(for_profile(session(server_id).profile))
    if detail_level == "compact":
        rows = [
            {k: v for k, v in r.items() if k not in ("rules", "revision")} for r in rows
        ]
    return page(rows, "workspaces", limit, cursor, detail_level)


@tool
def workspace_configure(
    workspace_id: str,
    root: str = "",
    rules: dict[str, Any] | None = None,
    enabled: bool | None = None,
    notify: bool | None = None,
    reset_index: bool = False,
    server_id: str = "",
) -> dict:
    """Configure local index scope. rules can set single, include, exclude, hash_small, max_depth and scan budgets. No remote writes."""
    return indexing.configure(
        for_profile(session(server_id).profile),
        workspace_id,
        root,
        rules,
        enabled,
        notify,
        reset_index,
    )


@tool
def workspace_refresh(
    workspace_id: str = "",
    path: str = "",
    cursor: str = "",
    hash_small: bool = False,
    server_id: str = "",
) -> dict:
    """Refresh one workspace or subtree. Resume incomplete scans with next_cursor. Never deletes files."""
    ssh = session(server_id)
    return indexing.refresh(
        for_profile(ssh.profile),
        ssh,
        workspace_id or projects.current().primary,
        path,
        cursor,
        hash_small,
    )


@tool
def workspace_tree(
    workspace_id: str = "",
    path: str = "",
    depth: int = 2,
    source: Source = "auto",
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
    server_id: str = "",
) -> dict:
    """Directory tree. auto reuses fresh snapshots. cache is offline."""
    return queries.tree(
        session(server_id),
        workspace_id or projects.current().primary,
        path,
        depth,
        source,
        detail_level,
        limit,
        cursor,
    )


@tool
def workspace_changes(
    workspace_id: str = "",
    after: int = 0,
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
    server_id: str = "",
    since: float = 0,
) -> dict:
    """Local change journal after a sequence. detail includes verified symbol/field changes."""
    return queries.changes(
        for_profile(session(server_id).profile),
        workspace_id,
        after,
        since,
        detail_level,
        limit,
        cursor,
    )


@tool
def list_directory(
    path: str = ".",
    server_id: str = "",
    source: Source = "live",
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
) -> dict:
    """List visible entries inside the workspace. Cache includes indexed items only."""
    return queries.listing(
        session(server_id), path, source, detail_level, limit, cursor
    )


@tool
def read_file(
    path: str,
    line: int = 1,
    tail_bytes: int = 0,
    server_id: str = "",
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
) -> dict:
    """Read live UTF-8 text from line 1 or later, or the end of a log. Continue with cursor."""
    return queries.text(
        session(server_id), path, line, tail_bytes, limit, cursor, detail_level
    )


@tool
def search_files(
    path: str = "",
    pattern: str = "*.py",
    needle: str = "",
    server_id: str = "",
    source: Source = "auto",
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
) -> dict:
    """Find relative paths by glob or literal text. Text search is live."""
    return queries.search_files(
        session(server_id),
        path or projects.current().code,
        pattern,
        needle,
        source,
        detail_level,
        limit,
        cursor,
    )


@tool
def search_symbols(
    query: str,
    kind: Literal["any", "class", "function", "import"] = "any",
    workspace_id: str = "",
    path: str = "",
    source: Source = "auto",
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
    server_id: str = "",
) -> dict:
    """Find Python definitions and imports. detail adds docstrings, bases, arguments and calls."""
    return queries.search(
        session(server_id),
        workspace_id or projects.current().primary,
        query,
        kind,
        source,
        detail_level,
        limit,
        cursor,
        path,
    )


@tool
def search_config(
    query: str,
    workspace_id: str = "",
    path: str = "",
    source: Source = "auto",
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
    server_id: str = "",
) -> dict:
    """Find YAML/JSON fields by key, e.g. learning_rate, batch_size, total_iter."""
    return queries.search(
        session(server_id),
        workspace_id or projects.current().primary,
        query,
        "config",
        source,
        detail_level,
        limit,
        cursor,
        path,
    )


@tool
def read_symbol(
    path: str,
    symbol: str,
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
    server_id: str = "",
) -> dict:
    """Read one verified live Python symbol by qualified name, e.g. Model.forward."""
    return queries.text(
        session(server_id), path, 1, 0, limit, cursor, detail_level, symbol
    )


@tool
def compare_files(
    left: str,
    right: str,
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
    server_id: str = "",
) -> dict:
    """Compare two live workspace files. Unified diff and changed Python symbols."""
    return queries.compare(session(server_id), left, right, detail_level, limit, cursor)


@tool
def compare_configs(
    left: str,
    right: str,
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
    server_id: str = "",
) -> dict:
    """Compare two live YAML or JSON configurations by field."""
    return queries.compare(
        session(server_id), left, right, detail_level, limit, cursor, True
    )


def ensure_worker(db, kind):
    try:
        return background.ensure(db, kind)
    except (OSError, RuntimeError, profiles.ProfileError):
        return False


Group = str
Direction = Literal["push", "pull"]


@tool
def sync_preview(
    group: Group,
    paths: list[str],
    direction: Direction = "push",
    server_id: str = "",
    detail_level: Detail = "compact",
) -> dict[str, Any]:
    """Compare SHA-256 for explicit relative files in a registered group. Use project_list for mappings. No writes."""
    ssh = session(server_id)
    data = plan(ssh, group, paths, direction)
    if detail_level == "compact":
        data["unchanged"] = sum(x["action"] == "same" for x in data["files"])
        data["files"] = [x for x in data["files"] if x["action"] != "same"]
    return data


@tool
def sync_diff(
    group: Group,
    path: str,
    server_id: str = "",
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
) -> dict[str, Any]:
    """Review one existing UTF-8 file. Unified diff from local to remote, with newline normalization. Optional server_id selects a server for this call only."""
    return sync_files.diff(session(server_id), group, path, detail_level, limit, cursor)


@tool
def sync_apply(
    group: Group,
    paths: list[str],
    preview: str,
    direction: Direction = "push",
    replace: bool = False,
    server_id: str = "",
) -> dict[str, Any]:
    """Apply a matching preview. Allow replace only for reviewed differences. Stops on conflict. No deletes. Optional server_id selects a server for this call only."""
    return sync_files.apply(
        session(server_id), group, paths, preview, direction, replace
    )


@tool
def fetch_result(path: str, server_id: str = "") -> dict[str, Any]:
    """Download one <=2 MiB result into the local project results folder. Never replace."""
    return sync_files.fetch_result(session(server_id), path)


@tool
def job_start(
    script: str,
    args: list[str],
    gpus: str,
    cwd: str = "",
    monitor: bool = True,
    interval_seconds: int | None = None,
    server_id: str = "",
    submission_id: str = "",
    allow_duplicate: bool = False,
    experiment_id: str = "",
    config_path: str = "",
    dataset_manifest: str = "",
    split: str = "",
    seed: int | None = None,
    artifact_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Start authorized training. Persist immutable inputs. Reuse unresolved submissions. Duplicate only by explicit request."""
    ssh = session(server_id)
    if monitor and interval_seconds is not None:
        watch.validate(interval_seconds)
    db = for_profile(ssh.profile)
    result = training.submit(
        db,
        ssh,
        script,
        args,
        cwd or projects.current().code,
        gpus,
        submission_id=submission_id,
        allow_duplicate=allow_duplicate,
        experiment_id=experiment_id,
        config_path=config_path,
        dataset_manifest=dataset_manifest,
        split=split,
        seed=seed,
        artifacts=artifact_paths,
    )
    result["server_id"] = ssh.profile.alias
    if monitor and result.get("recovered"):
        try:
            previous = db.get(result["job_id"], "watch")
        except ValueError:
            previous = None
        if previous and not previous["active"]:
            result["monitoring"] = False
            return compact_job(result)
    if monitor:
        try:
            watch.watch(db, result["job_id"], interval_seconds)
            result["monitoring"] = ensure_worker(db, "watch")
            result["interval_seconds"] = interval_seconds
        except Exception:  # noqa: BLE001 -- never turn a submitted job into an apparent submission failure
            result["monitoring"] = False
        if not result["monitoring"]:
            result["warning"] = (
                result.get("warning", "")
                + " Monitoring unavailable. Check job_status and retry monitor_start."
            ).strip()
    else:
        result["monitoring"] = False
    return compact_job(result)


@tool
def job_list(
    server_id: str = "",
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
    source: Source = "live",
) -> dict:
    """Managed job history. cache shows local submissions, live reconciles remote records."""
    ssh = session(server_id)
    db = for_profile(ssh.profile)
    if source == "cache":
        return history.jobs(db, ssh.profile.alias, detail_level, limit, cursor)
    rows = ssh.call("jobs", compact=detail_level == "compact")
    training.reconcile(db, rows)
    rows = [
        compact_job(dict(r, server_id=ssh.profile.alias), detail_level) for r in rows
    ]
    return page(
        rows,
        "result",
        limit,
        cursor,
        detail_level,
        5,
        2000,
        "live",
    )


@tool
def job_status(
    job_id: str,
    tail_bytes: int = 8192,
    server_id: str = "",
    detail_level: Detail = "compact",
) -> dict:
    """Live task state, recent metrics and failure excerpt. detail includes raw log tail."""
    ssh = session(server_id)
    check_id(job_id)
    data = ssh.call("status", job_id=job_id, size=tail_bytes)
    db = for_profile(ssh.profile)
    with db.write() as c:
        training.observe(c, data)
        for values in watch.observations(data.get("tail", "")):
            experiments.metrics(c, job_id, values)
    if data.get("state") == "finished":
        try:
            entries = experiments.collect(db, ssh, job_id, incremental=True)
            indexing.points(db, [{"entry": e} for e in entries], "artifacts", True)
        except Exception:  # noqa: BLE001 -- retain the confirmed process result
            data["warning"] = "Exit confirmed. Refresh experiment_artifacts separately."
    return compact_job(data, detail_level)


@tool
def job_stop(job_id: str, server_id: str = "") -> dict[str, Any]:
    """Request SIGTERM for one verified job group only when authorized. Check job_status afterwards. Optional server_id selects a server for this call only."""
    ssh = session(server_id)
    check_id(job_id)
    result = ssh.call("status", job_id=job_id, stop=True)
    with for_profile(ssh.profile).write() as c:
        training.observe(c, result)
    return compact_job(result)


@tool
def transfer_preview(
    local_path: str,
    remote_path: str,
    direction: Direction,
    sha256: str = "",
    server_id: str = "",
    replace: bool = False,
    chunk_mib: Literal[1, 2, 4] | None = None,
) -> dict[str, Any]:
    """Preview one dataset archive or weight using project-relative paths. Omit chunk_mib for 4 MiB or an existing task's size. No file writes."""
    ssh = session(server_id)
    return {
        "server_id": ssh.profile.alias,
        **transfers.preview(
            ssh,
            local_path,
            remote_path,
            direction,
            sha256,
            replace=replace,
            chunk_mib=chunk_mib,
            db=for_profile(ssh.profile) if chunk_mib is None else None,
        ),
    }


@tool
def transfer_start(
    local_path: str,
    remote_path: str,
    direction: Direction,
    transfer_id: str,
    sha256: str = "",
    server_id: str = "",
    replace: bool = False,
    chunk_mib: Literal[1, 2, 4] | None = None,
) -> dict[str, Any]:
    """Queue one verified transfer using the same parameters and ID as transfer_preview. Replacement needs explicit authorization and matching preview. Optional server_id selects a server for this call only."""
    ssh = session(server_id)
    db = for_profile(ssh.profile)
    row = transfers.enqueue(
        db,
        ssh,
        local_path,
        remote_path,
        direction,
        transfer_id,
        sha256,
        replace=replace,
        chunk_mib=chunk_mib,
    )
    return {
        "server_id": ssh.profile.alias,
        "task": row,
        "worker_running": ensure_worker(db, "transfer"),
    }


@tool
def transfer_status(
    transfer_id: str = "",
    server_id: str = "",
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
) -> dict:
    """Local queue progress and completed checksums."""
    ssh = session(server_id)
    db = for_profile(ssh.profile)
    return {
        "server_id": ssh.profile.alias,
        "worker_running": background.alive(db, "transfer"),
        **history.tasks(db, "transfer", transfer_id, detail_level, limit, cursor),
    }


@tool
def transfer_verify(transfer_id: str, server_id: str = "") -> dict:
    """Recompute both SHA-256 digests for one transfer and compare to the recorded hash."""
    ssh = session(server_id)
    return transfers.verify(for_profile(ssh.profile), ssh, transfer_id)


@tool
def transfer_pause(transfer_id: str, server_id: str = "") -> dict[str, Any]:
    """Pause after the current operation, retaining the partial. Publication may already be in flight. Optional server_id selects a server for this call only."""
    ssh = session(server_id)
    db = for_profile(ssh.profile)
    row = db.suspend(transfer_id, "transfer")
    background.wake(db, "transfer")
    return row


@tool
def transfer_resume(transfer_id: str, server_id: str = "") -> dict[str, Any]:
    """Resume a paused/interrupted transfer with source identity and prefix verification. Optional server_id selects a server for this call only."""
    ssh = session(server_id)
    db = for_profile(ssh.profile)
    old = db.get(transfer_id, "transfer")
    row = db.enqueue(transfer_id, "transfer", old["params"])
    return {
        "server_id": ssh.profile.alias,
        "task": row,
        "worker_running": ensure_worker(db, "transfer"),
    }


@tool
def monitor_start(
    job_id: str, interval_seconds: int | None = None, server_id: str = ""
) -> dict[str, Any]:
    """Watch an existing managed training job or change its interval (15..86400 seconds). Terminal-only status, no remote writes. Optional server_id selects a server for this call only."""
    ssh = session(server_id)
    check_id(job_id)
    if interval_seconds is not None:
        watch.validate(interval_seconds)
    meta = ssh.call("status", job_id=job_id, size=0)
    if meta["job_id"] != job_id:
        raise ValueError("Job mismatch")
    db = for_profile(ssh.profile)
    row = watch.watch(db, job_id, interval_seconds)
    return {
        "server_id": ssh.profile.alias,
        "task": row,
        "worker_running": ensure_worker(db, "watch"),
    }


@tool
def monitor_status(
    job_id: str = "",
    server_id: str = "",
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
) -> dict[str, Any]:
    """Read the local monitoring journal, including terminal return codes and terminal event history. No new SSH requests. Optional server_id selects a server for this call only."""
    ssh = session(server_id)
    db = for_profile(ssh.profile)
    return {
        "server_id": ssh.profile.alias,
        "worker_running": background.alive(db, "watch"),
        **history.tasks(db, "watch", job_id, detail_level, limit, cursor),
        "notifications": db.events(
            job_id=job_id, kind="watch", limit=3 if detail_level == "compact" else 50
        ),
    }


@tool
def monitor_stop(job_id: str, server_id: str = "") -> dict[str, Any]:
    """Stop local checks for one job. Does not send a stop request to training. Optional server_id selects a server for this call only."""
    ssh = session(server_id)
    db = for_profile(ssh.profile)
    row = db.suspend(job_id, "watch")
    background.wake(db, "watch")
    return row


@tool
def experiment_create(
    name: str,
    split: str = "",
    seed: int | None = None,
    artifact_paths: list[str] | None = None,
    server_id: str = "",
) -> dict:
    """Create a draft experiment locally, then pass experiment_id to job_start."""
    db = for_profile(session(server_id).profile)
    with db.write() as c:
        eid = experiments.reserve(
            c,
            db.profile.alias,
            name=name,
            split=split,
            seed=seed,
            artifacts=artifact_paths,
        )
    return {"experiment_id": eid, "state": "DRAFT"}


@tool
def experiment_list(
    server_id: str = "",
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
    artifact_path: str = "",
) -> dict:
    """Find experiments, optionally by associated checkpoint or result path."""
    db = for_profile(session(server_id).profile)
    return history.experiments(db, artifact_path, detail_level, limit, cursor)


@tool
def experiment_status(
    experiment_id: str, server_id: str = "", source: Source = "cache"
) -> dict:
    """Check the recorded experiment status or reconcile a live task."""
    return experiment_views.status(
        session(server_id), experiment_id, source, job_status
    )


@tool
def experiment_details(
    experiment_id: str,
    server_id: str = "",
    snapshot_path: str = "",
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
) -> dict:
    """Recorded inputs and hashes. snapshot_path reads an immutable local copy by path."""
    return experiment_views.details(
        session(server_id), experiment_id, snapshot_path, detail_level, limit, cursor
    )


@tool
def experiment_compare(
    left: str,
    right: str,
    server_id: str = "",
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
) -> dict:
    """Compare frozen inputs, source hashes and configuration fields."""
    return experiment_views.compare(
        session(server_id), left, right, detail_level, limit, cursor
    )


@tool
def experiment_artifacts(
    experiment_id: str,
    server_id: str = "",
    source: Source = "cache",
    paths: list[str] | None = None,
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
    verify_paths: list[str] | None = None,
) -> dict:
    """List recorded artifacts. live refreshes linked files and can associate explicit evaluation paths."""
    return experiment_views.artifacts(
        session(server_id),
        experiment_id,
        source,
        paths,
        detail_level,
        limit,
        cursor,
        verify_paths,
    )


@tool
def experiment_metrics(
    experiment_id: str,
    server_id: str = "",
    detail_level: Detail = "compact",
    limit: int = 0,
    cursor: str = "",
) -> dict:
    """Query recorded losses, PSNR, SSIM and validation metrics with source."""
    return experiment_views.metrics(
        session(server_id), experiment_id, detail_level, limit, cursor
    )


@tool
def server_overview(
    server_id: str = "",
    all_servers: bool = False,
    sections: list[
        Literal["workspace", "jobs", "transfers", "monitor", "experiments", "incidents"]
    ]
    | None = None,
) -> dict:
    """One local summary for PTC. Choose workspace, jobs, transfers, monitor, experiments or incidents. Omit sections for all. No SSH."""
    import diagnostics

    return diagnostics.overview(server_id, all_servers, sections)


@tool
def server_diagnose(server_id: str = "", source: Source = "cache") -> dict:
    """Check local integrity, identity and workers. live checks SSH and GPU without changing defaults."""
    import diagnostics

    return diagnostics.diagnose(session(server_id).profile, source == "live")


if __name__ == "__main__":
    raise SystemExit("Use launch.py")
