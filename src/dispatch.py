"""MCP registration, request isolation, worker selection and local journaling."""

import asyncio
import functools
import inspect
import sqlite3
import threading
import time
import uuid
import weakref
from concurrent.futures import ThreadPoolExecutor

from mcp.types import CallToolResult

import projects
import timings
from responses import LOCAL_CONFIG_TOOLS, authorize, payload, version
from structure import encode

_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ssh")
_priority = ThreadPoolExecutor(max_workers=4, thread_name_prefix="jobs")
_sessions = weakref.WeakKeyDictionary()
_guard = threading.Lock()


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

            queued = time.perf_counter()

            def run():
                started = time.perf_counter()
                timing = timings.begin(queued)
                size = None
                project = outcome = failure = None
                try:
                    from ledger import request

                    with timings.stage("config_ms"):
                        project = projects.choose(projects.catalog(), requested)
                        if name not in LOCAL_CONFIG_TOOLS:
                            projects.require(project)
                    with projects.bind(project), request():
                        outcome = invoke()
                        if project:
                            outcome.setdefault("project_id", project.id)
                    with timings.stage("serialize_ms"):
                        response = payload(name, outcome, protocol)
                        if timing:
                            try:
                                size = len(encode(outcome).encode("utf8"))
                            except (ValueError, TypeError, RecursionError):
                                size = None
                    return response
                except BaseException as exc:
                    failure = exc
                    raise
                finally:
                    try:
                        elapsed = (time.perf_counter() - started) * 1000
                        log_start = time.perf_counter()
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
                    finally:
                        if timing:
                            timing.values["calllog_ms"] = (
                                time.perf_counter() - log_start
                            ) * 1000
                            timing.finish(name, failure is None, size)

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

            return await asyncio.get_running_loop().run_in_executor(pool, run)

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
