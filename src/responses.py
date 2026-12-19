"""MCP response budgets and version-bound continuation cursors."""

import hashlib
import os
import re
from typing import Literal

from mcp.types import CallToolResult, TextContent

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
