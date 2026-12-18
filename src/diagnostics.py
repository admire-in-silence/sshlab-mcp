"""Local health and explicit SSH probes. Avoid disclosing addresses or secrets."""

import argparse
import json
import sqlite3
import sys
import time

import background
import indexing
import profiles
from connections import session
from ledger import for_profile
from queries import health


def describe(profile):
    db = for_profile(profile)
    indexes = indexing.listing(db)
    with db.db() as c:
        checked = c.execute(
            "SELECT checked,host_key IS NOT NULL FROM servers"
        ).fetchone()
        count = c.execute("SELECT COUNT(*) FROM experiments").fetchone()[0]
        errors = [
            dict(r)
            for r in c.execute(
                "SELECT name,created FROM events WHERE name LIKE 'offline%' OR name LIKE 'blocked%' OR name LIKE 'unknown%' ORDER BY seq DESC LIMIT 3"
            )
        ]
        unresolved = c.execute(
            "SELECT COUNT(*) FROM submissions WHERE task_status IN ('PREPARED','UNKNOWN','STARTING')"
        ).fetchone()[0]
        training = c.execute(
            "SELECT COUNT(*) FROM submissions WHERE task_status='RUNNING'"
        ).fetchone()[0]
    return {
        "server_id": profile.alias,
        "source": "cache",
        "last_live_check": checked[0],
        "host_identity_registered": bool(checked[1]),
        "experiments": count,
        "unresolved": unresolved,
        "running_at_last_check": training,
        "recent_incidents": errors,
        "workers": {
            k: {
                "active": len(db.rows(k, active=True, limit=None)),
                "running": background.alive(db, k),
            }
            for k in ("watch", "transfer")
        },
        "indexed": sum(w["entries"] for w in indexes),
        "incomplete": [
            w["workspace_id"]
            for w in indexes
            if w["last_scan"] in ("unknown", "unstable", "partial")
        ],
    }


def overview(alias="", all_servers=False):
    rows = []
    for p in profiles.load()[1].values() if all_servers else [profiles.select(alias)]:
        try:
            rows.append(describe(p))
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
