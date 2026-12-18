"""MCP response budgets and version-bound continuation cursors."""

import asyncio
import functools
import hashlib
import inspect
import os
import re
import sqlite3
import threading
import time
import uuid
import weakref
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

from mcp.types import CallToolResult, TextContent

import projects
import watch
from structure import encode
from worker import JOB_FIELDS

Detail = Literal["compact", "detail", "full"]
LOCAL_CONFIG_TOOLS = frozenset(
    {
        "project_list",
        "server_list",
        "config_status",
        "client_config",
        "project_add",
        "server_add",
    }
)
Source = Literal["auto", "cache", "live"]
_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ssh")
_priority = ThreadPoolExecutor(max_workers=4, thread_name_prefix="jobs")
_sessions = weakref.WeakKeyDictionary()
_guard = threading.Lock()


def authorize(p, name, kw):
    if name.startswith("workspace_") and name != "workspace_status":
        p.require("INDEX")
    if name in (
        "read_file",
        "list_directory",
        "read_symbol",
        "search_files",
        "search_symbols",
        "search_config",
        "compare_files",
        "compare_configs",
        "experiment_details",
        "experiment_compare",
    ):
        p.require("READ")
    if name in ("search_symbols", "search_config") or (
        name in ("list_directory", "search_files") and kw.get("source") == "cache"
    ):
        p.require("INDEX")
    if name == "workspace_changes" and kw.get("detail_level", "compact") != "compact":
        p.require("READ")
    if name.startswith("sync_"):
        p.require("SYNC", "READ")
    if name in ("job_start", "job_stop"):
        p.require("EXECUTE")
        if name == "job_start":
            p.require("READ")
    if name in ("transfer_start", "transfer_preview"):
        p.require("UPLOAD" if kw["direction"] == "push" else "DOWNLOAD")
    if name in ("transfer_verify", "transfer_resume"):
        from ledger import for_profile

        row = for_profile(p).get(kw["transfer_id"], "transfer")
        p.require("UPLOAD" if row["params"]["direction"] == "push" else "DOWNLOAD")
    if name == "fetch_result":
        p.require("DOWNLOAD", "READ")
    if name == "experiment_artifacts" and kw.get("verify_paths"):
        p.require("DOWNLOAD")
    if name in (
        "job_status",
        "job_list",
        "monitor_start",
        "experiment_artifacts",
        "experiment_metrics",
        "monitor_status",
    ) or (name == "experiment_status" and kw.get("source") == "live"):
        p.require("READ")


def version(items):
    return hashlib.sha256(encode(items).encode()).hexdigest()[:16]


def start_at(cursor, token, total=None):
    if not cursor:
        return 0
    head, sep, n = cursor.partition(".")
    if (
        not sep
        or head != str(token)
        or not n.isdigit()
        or (total is not None and int(n) > total)
    ):
        raise ValueError("Snapshot changed or cursor expired. Restart the query.")
    return int(n)


def bounds(end, total, token, source):
    return {
        "source": source,
        "snapshot_version": token,
        "has_more": end < total,
        "truncated": end < total,
        **({"next_cursor": f"{token}.{end}"} if end < total else {}),
    }


def page(
    rows,
    name,
    limit,
    cursor,
    detail_level,
    default=15,
    budget=2500,
    source="cache",
    token=None,
):
    return window(
        len(rows),
        token or version(rows),
        lambda start, n: rows[start : start + n],
        name,
        limit,
        cursor,
        detail_level,
        default,
        budget,
        source,
    )


def page_size(limit, detail_level, default=15):
    if not 0 <= limit <= 500:
        raise ValueError("limit must be 0..500")
    return (
        limit
        or {"compact": default, "detail": max(default, 50), "full": 500}[detail_level]
    )


def window(
    total,
    token,
    fetch,
    name,
    limit,
    cursor,
    detail_level,
    default=15,
    budget=2500,
    source="cache",
):
    """Load at most one page from the same snapshot used for count and token."""
    n = page_size(limit, detail_level, default)
    start = start_at(cursor, token, total)
    cap = {"compact": budget, "detail": 16000, "full": 64000}[detail_level]
    out = []
    for row in fetch(start, n):
        size = len(encode(row)) + 1
        if out and size > cap:
            break
        cap -= size
        out.append(row)
    return {
        name: out,
        "total": total,
        **bounds(start + len(out), total, token, source),
    }


def text_page(
    text,
    field,
    limit,
    cursor,
    detail_level,
    token=None,
    default_lines=60,
    source="live",
):
    if not 0 <= limit <= 5000:
        raise ValueError("limit must be 0..5000")
    cap = {"compact": 4000, "detail": 16000, "full": 64000}[detail_level]
    n = limit or {"compact": default_lines, "detail": 300, "full": 5000}[detail_level]
    token = token or version(text)
    start = start_at(cursor, token, len(text))
    lines = text[start : start + cap].splitlines(True)
    result = "".join(lines[:n])
    return {field: result, **bounds(start + len(result), len(text), token, source)}


def compact_job(row, level="compact"):
    if level != "compact":
        return row
    base = {k: row[k] for k in JOB_FIELDS if row.get(k) is not None}
    if row.get("tail"):
        metrics = watch.latest_metrics(row["tail"])
        if metrics:
            base["metrics"] = metrics
        if row.get("returncode") or re.search(
            "Traceback|Error:|out of memory", row["tail"], re.IGNORECASE
        ):
            lines = [x for x in row["tail"].splitlines() if x.strip()]
            base["error_excerpt"] = "\n".join(lines[-10:])[-1200:]
        elif not metrics:
            base["tail"] = row["tail"][-300:]
        if len(row["tail"]) > len(base.get("tail", "")):
            base["log_excerpt_only"] = True
    return base


def compact_task(row, level="compact"):
    if level != "compact":
        return row
    result = {k: row[k] for k in ("id", "kind", "active", "state")}
    if row["active"] and row["kind"] == "watch":
        result["due"] = round(row["due"])
    fields = (
        "bytes",
        "size",
        "eta_seconds",
        "sha256",
        "error",
        "retries",
        "returncode",
        "checked_at",
        "effective_interval",
        "metrics",
        "smoothed_eta",
        "gpus",
        "bytes_per_second",
        "warning",
        "resumed_from",
    )
    result["detail"] = {
        k: row["detail"][k] for k in fields if row["detail"].get(k) is not None
    }
    if row["kind"] == "watch":
        result["mode"] = row["params"].get("mode", "fixed")
    else:
        result.update(
            {
                k: row["params"][k]
                for k in ("remote_path", "direction")
                if k in row["params"]
            }
        )
    return result


def payload(name, data, protocol=""):
    """One full serialization. Legacy clients and opt-in text clients read content directly."""
    if os.getenv("SSHLAB_MCP_TEXT_ONLY") == "1" or (
        protocol and protocol < "2025-06-18"
    ):
        return CallToolResult(content=[TextContent(type="text", text=encode(data))])
    hint = {
        k: data[k]
        for k in (
            "project_id",
            "server_id",
            "state",
            "total",
            "has_more",
            "warning",
            "journal_warning",
            "error",
        )
        if data.get(k)
    }
    return CallToolResult(
        content=[TextContent(type="text", text=encode(hint) if hint else name)],
        structuredContent=data,
    )


def registrar(mcp):
    def register(fn):
        sig = inspect.signature(fn)
        name = fn.__name__

        async def wrapped(**kw):
            ctx = mcp.get_context()
            requested = kw.pop("project_id", "")
            protocol = ""
            try:
                session = ctx.session
                protocol = getattr(
                    getattr(session, "client_params", None), "protocolVersion", ""
                )
                with _guard:
                    identity = _sessions.setdefault(session, uuid.uuid4().hex)
            except (LookupError, ValueError, RuntimeError):
                identity = "local"
            pool = (
                _priority
                if name
                in {
                    "job_status",
                    "job_stop",
                    "monitor_start",
                    "monitor_stop",
                    "monitor_status",
                    "transfer_pause",
                }
                else _pool
            )

            def run():
                started = time.perf_counter()
                project = outcome = failure = None
                try:
                    from ledger import request

                    project = projects.choose(projects.catalog(), requested)
                    if name not in LOCAL_CONFIG_TOOLS:
                        projects.require(project)
                    with projects.bind(project), request():
                        outcome = invoke()
                        if project:
                            outcome.setdefault("project_id", project.id)
                        return outcome
                except BaseException as exc:
                    failure = exc
                    raise
                finally:
                    try:
                        elapsed = (time.perf_counter() - started) * 1000
                        import calllog

                        calllog.record(
                            name,
                            dict(kw, project_id=requested),
                            outcome,
                            error=failure,
                            ok=failure is None,
                            duration_ms=elapsed,
                            session=identity,
                            protocol=protocol,
                            project_id=project.id if project else requested,
                            server_id=(outcome or {}).get("server_id")
                            or kw.get("server_id", ""),
                        )
                    except Exception:  # noqa: BLE001, S110 -- preserve the original result or exception.
                        pass

            def invoke():
                import indexing
                import profiles
                from ledger import for_profile

                alias = kw.get("server_id", "")
                discover = name in LOCAL_CONFIG_TOOLS or (
                    name == "server_overview" and kw.get("all_servers") and not alias
                )
                if not discover:
                    p = profiles.select(alias)
                    alias = kw["server_id"] = p.alias
                    authorize(p, name, kw)
                    # Never start another project's queues on local discovery or
                    # cache reads. The startup project is recovered by launch.py.
                    if kw.get("source") == "live" or name in {
                        "job_start",
                        "monitor_start",
                        "transfer_start",
                        "transfer_resume",
                        "workspace_refresh",
                        "sync_apply",
                    }:
                        import background

                        background.recover_once(p.project)
                    through = None
                    if "INDEX" in p.permissions:
                        try:
                            through = indexing.watermark(for_profile(p))
                        except (ValueError, sqlite3.Error, OSError):
                            if name not in ("server_diagnose", "server_overview"):
                                raise
                    if name == "search_files" and "INDEX" not in p.permissions:
                        kw["source"] = "live"
                from connections import priority

                with priority(pool is _priority, None if discover else p):
                    try:
                        result = fn(**kw)
                    except Exception as exc:
                        if name in {
                            "sync_apply",
                            "transfer_start",
                            "transfer_resume",
                            "job_start",
                            "job_stop",
                            "monitor_start",
                            "workspace_refresh",
                            "workspace_configure",
                        }:
                            try:
                                for_profile(p).operation(
                                    name,
                                    kw.get("submission_id")
                                    or kw.get("job_id")
                                    or kw.get("transfer_id")
                                    or "",
                                    type(exc).__name__,
                                )
                            except (
                                sqlite3.Error,
                                OSError,
                                ValueError,
                                RuntimeError,
                            ) as journal_error:
                                exc.add_note(
                                    "Local journal unavailable: "
                                    + type(journal_error).__name__
                                )
                        raise
                if isinstance(result, list):
                    result = {"result": result}
                if alias and not discover:
                    result.setdefault("server_id", alias)
                    try:
                        db = for_profile(profiles.select(alias, p.scope))
                        if through is not None and "INDEX" in db.profile.permissions:
                            seen = (
                                [
                                    r["seq"]
                                    for r in result.get("changes", [])
                                    if isinstance(r, dict) and "seq" in r
                                ]
                                if name == "workspace_changes"
                                else []
                            )
                            summary = indexing.alerts(db, identity, through, seen)
                            if summary:
                                result["file_changes"] = summary
                        if name in {
                            "sync_apply",
                            "transfer_start",
                            "transfer_pause",
                            "transfer_resume",
                            "job_start",
                            "job_stop",
                            "monitor_start",
                            "monitor_stop",
                            "experiment_create",
                            "workspace_refresh",
                        }:
                            ref = (
                                result.get("job_id")
                                or result.get("id")
                                or result.get("experiment_id")
                                or result.get("scan_id")
                                or result.get("task", {}).get("id", "")
                            )
                            db.operation(
                                name,
                                ref,
                                result.get("state") or result.get("status") or "ok",
                            )
                    except Exception:  # noqa: BLE001 -- retain the actual operation result
                        result["journal_warning"] = (
                            "Check local journal. Verify outcome before retry."
                        )
                if "source" not in result:
                    result["source"] = (
                        "cache"
                        if name
                        in {
                            "server_list",
                            "project_list",
                            "config_status",
                            "client_config",
                            "project_add",
                            "server_add",
                            "workspace_configure",
                            "transfer_status",
                            "transfer_pause",
                            "transfer_resume",
                            "monitor_stop",
                            "monitor_status",
                            "experiment_create",
                            "experiment_list",
                            "experiment_details",
                            "experiment_compare",
                            "experiment_metrics",
                            "server_overview",
                        }
                        or (name == "experiment_status" and kw.get("source") != "live")
                        else "live"
                    )
                result.setdefault("has_more", False)
                result.setdefault("truncated", result["has_more"])
                if "snapshot_version" not in result:
                    result["snapshot_version"] = version(result)
                return result

            data = await asyncio.get_running_loop().run_in_executor(pool, run)
            return payload(name, data, protocol)

        functools.update_wrapper(wrapped, fn)
        project_id = inspect.Parameter(
            "project_id", inspect.Parameter.KEYWORD_ONLY, default="", annotation=str
        )
        wrapped.__signature__ = sig.replace(
            parameters=[*sig.parameters.values(), project_id],
            return_annotation=CallToolResult,
        )
        mcp.add_tool(wrapped, name=name)
        return fn

    return register
