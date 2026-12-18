"""Backup validated local configuration and SQLite snapshots. Never restore in place."""

import argparse
import hashlib
import json
import sqlite3
import sys
import time
import uuid
from contextlib import closing

import ledger
import profiles
import projects


def digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def snapshot(source, target):
    if source.is_symlink() or source.resolve() != source or not source.is_file():
        raise ValueError("Unexpected database location")
    with target.open("xb"):
        pass
    with (
        closing(
            sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=15)
        ) as src,
        closing(sqlite3.connect(target)) as dst,
    ):
        src.backup(dst)
        if (
            dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            or dst.execute("PRAGMA foreign_key_check").fetchone()
        ):
            raise sqlite3.DatabaseError("Invalid snapshot")
        version = dst.execute("PRAGMA user_version").fetchone()[0]
        if version >= 21:
            identity = dst.execute("SELECT scope FROM servers").fetchall()
            if identity != [(source.parent.name,)]:
                raise ValueError("Unexpected server identity")
    return {"version": version, "sha256": digest(target)}


def create(alias="", all_servers=False):
    config = profiles.CONFIG
    before = config.read_bytes()
    active, entries = profiles.load()
    if not entries or not all_servers and (alias or active) not in entries:
        raise profiles.ProfileError("Unknown server")
    profiles_to_save = entries.values() if all_servers else [entries[alias or active]]
    key = time.strftime("manual-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:10]
    project = projects.current()
    project_bytes = projects.REGISTRY.read_bytes()
    projects.verify(project)
    folder = project.state / "rollback" / key
    settings = config.parent / "backups" / key
    for p in (folder, settings):
        if p.resolve() != p:
            raise ValueError("Unexpected backup location")
        p.mkdir(parents=True, exist_ok=False)
    result = {}
    for profile in profiles_to_save:
        path = ledger.directory(profile) / "tasks.sqlite3"
        if path.exists():
            target = folder / profile.scope / "tasks.sqlite3"
            target.parent.mkdir()
            result[profile.alias] = dict(snapshot(path, target), scope=profile.scope)
        else:
            result[profile.alias] = {"absent": True}
    if config.read_bytes() != before or projects.REGISTRY.read_bytes() != project_bytes:
        raise ValueError("Configuration changed")
    saved_projects = settings / "projects.toml"
    with saved_projects.open("xb") as f:
        f.write(project_bytes)
    saved = settings / "servers.toml"
    with saved.open("xb") as f:
        f.write(before)
    manifest = {
        "created": time.time(),
        "databases": result,
        "config_sha256": digest(saved),
        "project_id": project.id,
        "projects_sha256": digest(saved_projects),
    }
    with (folder / "manifest.json").open("x", encoding="utf8") as f:
        json.dump(manifest, f, indent=2)
    return key, result


def main():
    parser = argparse.ArgumentParser(
        prog="sshlab-mcp.sh backup",
        description="备份本机服务器状态库与连接配置，不访问 SSH。",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--server", default="")
    group.add_argument("--all", action="store_true")
    opts = parser.parse_args()
    try:
        key, results = create(opts.server, opts.all)
    except (ValueError, sqlite3.Error, OSError, profiles.ProfileError) as exc:
        sys.exit(
            f"备份未完成。请检查配置、状态库完整性和磁盘空间。({type(exc).__name__})"
        )
    print(f"已备份本机连接配置和所选状态库。备份编号 {key}")
    for alias, info in results.items():
        print(
            f"[{alias}]",
            "尚无本地状态库"
            if info.get("absent")
            else f"结构版本 {info['version']}，完整性和外键检查通过。",
        )


if __name__ == "__main__":
    main()
