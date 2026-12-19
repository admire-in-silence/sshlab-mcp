"""Local health and explicit SSH probes. Avoid disclosing addresses or secrets."""

import argparse
import json
import sqlite3
import sys
import time

import background
import calllog
import indexing
import profiles
from connections import session
from ledger import for_profile
from queries import health

SECTIONS = {"workspace", "jobs", "transfers", "monitor", "experiments", "incidents"}


def describe(profile, sections=None):
    """Read just the requested groups. Preserve all original fields by default."""
    selected = SECTIONS if sections is None else set(sections)
    db = for_profile(profile)
    result = {"server_id": profile.alias, "source": "cache"}
    if "workspace" in selected:
        indexes = indexing.listing(db)
        result.update(
            indexed=sum(w["entries"] for w in indexes),
            incomplete=[
                w["workspace_id"]
                for w in indexes
                if w["last_scan"] in ("unknown", "unstable", "partial")
            ],
            stale=any(w["stale"] for w in indexes if w["enabled"]),
        )
    with db.db() as c:
        c.execute("BEGIN")
        checked = c.execute(
            "SELECT checked,host_key IS NOT NULL FROM servers"
        ).fetchone()
        result.update(
            last_live_check=checked[0], host_identity_registered=bool(checked[1])
        )
        if "experiments" in selected:
            result["experiments"] = c.execute(
                "SELECT COUNT(*) FROM experiments"
            ).fetchone()[0]
        if "incidents" in selected:
            result["recent_incidents"] = [
                dict(r)
                for r in c.execute(
                    "SELECT name,created FROM events WHERE name LIKE 'offline%' OR name LIKE 'blocked%' OR name LIKE 'unknown%' ORDER BY seq DESC LIMIT 3"
                )
            ]
        if "jobs" in selected:
            counts = dict(
                c.execute(
                    "SELECT task_status,count(*) FROM submissions WHERE task_status!='REUSED' GROUP BY task_status"
                )
            )
            result["unresolved"] = sum(
                counts.get(k, 0) for k in ("PREPARED", "UNKNOWN", "STARTING")
            )
            result["running_at_last_check"] = counts.get("RUNNING", 0)
            result["jobs"] = {
                "running": result["running_at_last_check"],
                "failed": counts.get("FAILED", 0),
                "unresolved": result["unresolved"],
                "total": sum(counts.values()),
            }
        for section, kind in (("monitor", "watch"), ("transfers", "transfer")):
            if section not in selected:
                continue
            counts = c.execute(
                """SELECT count(*),count(*) FILTER (WHERE active=1),
                   count(*) FILTER (WHERE state='paused'),count(*) FILTER (WHERE state='blocked')
                   FROM work WHERE kind=?""",
                (kind,),
            ).fetchone()
            result[section] = dict(
                zip(("total", "active", "paused", "blocked"), counts, strict=True)
            )
            result.setdefault("workers", {})[kind] = {
                "active": counts[1],
                "running": background.alive(db, kind),
            }
    return result


def overview(alias="", all_servers=False, sections=None):
    if sections is not None and (not sections or set(sections) - SECTIONS):
        raise ValueError("Unknown or empty overview sections")
    rows = []
    for p in profiles.load()[1].values() if all_servers else [profiles.select(alias)]:
        try:
            rows.append(describe(p, sections))
        except (sqlite3.Error, OSError, ValueError, profiles.ProfileError):
            rows.append(
                {
                    "server_id": p.alias,
                    "error": "Local database unavailable. Check backup and configuration.",
                }
            )
    return {"servers": rows}


def diagnose(profile, live=False):
    try:
        db = for_profile(profile)
        info = describe(profile)
        info["integrity_ok"] = db.integrity()
        info["call_log"] = calllog.stats()
    except (sqlite3.Error, OSError, ValueError):
        return {
            "server_id": profile.alias,
            "source": "cache",
            "integrity_ok": False,
            "error": "Local database unavailable",
        }
    if live:
        try:
            data = health(session(profile.alias), "live")
            info.update(
                source="live",
                connected=True,
                checked_at=time.time(),
                gpu_count=len(data.get("gpu", [])),
                workspace_ok=data.get("root") == profile.root
                and data.get("python") == profile.python,
                free_gib=data.get("free_gib"),
            )
        except (OSError, ValueError, profiles.ProfileError, RuntimeError):
            info.update(
                connected=False,
                requested_source="live",
                error="Check SSH identity, configuration and credentials",
            )
    return info


def main():
    parser = argparse.ArgumentParser(prog="sshlab-mcp.sh")
    parser.add_argument("command", choices=("doctor", "index"))
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--server", default="")
    target.add_argument("--all", action="store_true")
    parser.add_argument("--workspace", default="")
    parser.add_argument("--cursor", default="")
    action = parser.add_mutually_exclusive_group()
    for flag in ("status", "changes", "refresh", "live"):
        action.add_argument("--" + flag, action="store_true")
    args = parser.parse_args()
    if args.command == "doctor" and (
        args.changes or args.refresh or args.workspace or args.cursor
    ):
        parser.error("doctor accepts --live, --server or --all")
    if args.command == "index" and args.live:
        parser.error("Use index --refresh")
    profiles_list = (
        profiles.load()[1].values() if args.all else [profiles.select(args.server)]
    )
    rc = 0
    for p in profiles_list:
        print(f"[{p.alias}]")
        if args.command == "doctor":
            item = diagnose(p, args.live)
            print(json.dumps(item, ensure_ascii=False, indent=2))
            if (
                item.get("error")
                or not item["integrity_ok"]
                or item.get("workspace_ok") is False
            ):
                rc = 1
        else:
            p.require("INDEX")
            db = for_profile(p)
            if args.refresh:
                keys = (
                    [args.workspace]
                    if args.workspace
                    else [
                        r["workspace_id"] for r in indexing.listing(db) if r["enabled"]
                    ]
                )
                if args.cursor and len(keys) != 1:
                    parser.error("Select one workspace to resume a scan")
                for key in keys:
                    result = indexing.refresh(
                        db, session(p.alias), key, cursor=args.cursor
                    )
                    print(json.dumps(result, ensure_ascii=False))
                    if not result["complete"]:
                        rc = 1
            elif args.changes:
                rows = indexing.changes(db, args.workspace, limit=30)
                if not rows:
                    print("当前没有已记录的文件变化。")
                for row in rows:
                    print(row["seq"], row["kind"], row["workspace_id"], row["path"])
            else:
                for r in indexing.listing(db):
                    if args.workspace and r["workspace_id"] != args.workspace:
                        continue
                    print(
                        r["workspace_id"],
                        r["root"],
                        r["entries"],
                        "项",
                        r["last_scan"] or "尚无完整扫描",
                        "已停用" if not r["enabled"] else "",
                    )
    return rc


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (
        profiles.ProfileError,
        ValueError,
        RuntimeError,
        sqlite3.Error,
        OSError,
    ) as exc:
        sys.exit(
            f"诊断失败。请核对服务器别名、工作区和本地状态库。({type(exc).__name__})"
        )
