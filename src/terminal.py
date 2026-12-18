"""Text-only viewer. Never writes to MCP stdout and never opens a new window."""

import argparse
import sqlite3
import sys
import time

import profiles
import projects
from ledger import Ledger, check_id
from watch import formatted

LABELS = {
    "paused": "已暂停",
    "queued": "排队中",
    "retrying": "等待重试",
    "copying": "传输中",
    "complete": "传输完成",
    "checking_source": "校验源文件",
    "checking_target": "校验目标文件",
    "checking_partial": "校验已有分块",
    "checking_prefix": "校验源文件前缀",
    "publishing": "发布中",
    "blocked": "等待处理",
    "unknown": "待核实",
    "unavailable": "连接异常",
    "running": "训练中",
    "succeeded": "正常结束",
    "failed": "异常退出",
    "stopped": "进程被终止",
}


def summary(row):
    state = row["state"]
    data = row["detail"]
    label = LABELS.get(state, state)
    if state == "paused" and row["kind"] == "watch":
        label = "已停止监控，训练状态未确认"
    message = f"[{label}] {row['id']}  "
    if row["kind"] == "transfer":
        total = row["params"]["source"][2]
        path = row["params"].get("remote_path", "")
        if path:
            direction = "上传" if row["params"]["direction"] == "push" else "下载"
            message += f"{direction} {path.rsplit('/', 1)[-1]}  "
        saved = data.get("bytes", 0)
        rate = data.get("bytes_per_second", 0)
        message += f"{saved:,}/{total:,} B"
        if total:
            message += f"  {saved / total * 100:.1f}%"
        if rate and state == "copying":
            message += f"  {rate / 1048576:.2f} MiB/s  预计剩余 {data.get('eta_seconds', 0)} 秒"
        if state.startswith("checking_"):
            message += f"  已校验 {data.get('checked', 0):,} B"
    else:
        message += f"GPU {data.get('gpus', '—')}  {'自适应' if row['params'].get('mode') == 'auto' else '固定'}检查周期 {data.get('effective_interval', row['params']['interval'])} 秒"
        if data.get("metrics"):
            metrics = data["metrics"]
            message += "  " + " ".join(
                f"{k}={v}" for k, v in metrics.items() if k != "eta_seconds"
            )
        if data.get("smoothed_eta") is not None:
            message += f"  预计剩余 {data['smoothed_eta']} 秒"
        if "returncode" in data:
            message += f"  退出码 {data['returncode']}"
    return "".join(c if c.isprintable() else " " for c in message)


def is_running(db, kind):
    # Use only the local lock. Viewing status must never connect to a server.
    from background import alive

    return alive(db, kind)


def unavailable_workers(db, kinds, offline_since):
    # Give a just-started worker time to acquire the lock before reporting it missing.
    for kind in set(offline_since) - kinds:
        offline_since.pop(kind)
    missing = set()
    for kind in kinds:
        if is_running(db, kind):
            offline_since.pop(kind, None)
        else:
            now = time.monotonic()
            if now - offline_since.setdefault(kind, now) > 4:
                missing.add(kind)
    return missing


def show_pauses(db, key, first, departed, events):
    # Pauses have no completion event. A blocked transfer usually has its own message.
    if first and not key:
        items = db.rows("watch") + db.rows("transfer")
    else:
        items = [db.get(k) for k in ([key] if first else sorted(departed))]
    reported = {event["id"] for event in events}
    for row in items:
        if row["state"] == "paused" or (
            row["state"] == "blocked" and row["id"] not in reported
        ):
            print(summary(row), flush=True)


def render(db, mode, key="", interval=1):
    if db.profile:
        print(
            f"服务器  {db.profile.alias}  |  {db.profile.name or db.profile.alias}",
            flush=True,
        )
    if key:
        db.get(key)
    previous = {}
    seq = 0
    first = True
    wait_for_end = mode in ("interactive", "wait")
    display = mode != "once"
    last_update = 0
    previous_active = set()
    offline_since = {}
    warned = set()
    if display:
        print("Remote SSH  |  训练与文件传输", flush=True)
        print("仅显示本项目在本机登记的任务。", flush=True)
    while True:
        if first:
            events = list(reversed(db.events(job_id=key)))
            if display and events:
                events = events[-3:]
                print("\n最近记录", flush=True)
        else:
            events = db.since(seq, key)
        for ev in events:
            print(formatted(ev), flush=True)
            seq = ev["seq"]
        rows = (
            [db.get(key)]
            if key
            else db.rows("watch", active=True, limit=None)
            + db.rows("transfer", active=True, limit=None)
        )
        active = {row["id"] for row in rows if row["active"]}
        if mode == "once":
            for kind in sorted({row["kind"] for row in rows if row["active"]}):
                if not is_running(db, kind):
                    print(
                        f"{'训练监控' if kind == 'watch' else '文件传输'}后台进程未运行，以下为上次记录，实际状态待核实。",
                        flush=True,
                    )
        departed = previous_active - active
        if first or departed:
            show_pauses(db, key, first, departed, events)
            for task in departed:
                previous.pop(task, None)
        if display:
            kinds = {row["kind"] for row in rows if row["active"]}
            missing_workers = unavailable_workers(db, kinds, offline_since)
            for kind in sorted(missing_workers - warned):
                label = "训练监控" if kind == "watch" else "文件传输"
                print(
                    f"{label}后台进程未运行，记录中的任务仍未完成。重新打开项目可恢复队列。",
                    flush=True,
                )
            warned = missing_workers
            if wait_for_end and kinds and missing_workers == kinds:
                print(
                    "当前没有可继续刷新的后台进程。远端任务的实际状态待核实。",
                    flush=True,
                )
                return
        if (
            display
            and active
            and (
                first
                or previous_active != active
                or time.monotonic() - last_update >= 30
            )
        ):
            last_update = time.monotonic()
            stamp = time.strftime("%H:%M:%S")
            print(
                f"\n[{stamp}] 还有 {len(active)} 个任务未完成，请等待。正在自动刷新，按 Ctrl+C 可退出查看。",
                flush=True,
            )
        for row in rows:
            if not row["active"] and (
                not first or events or row["state"] in ("paused", "blocked")
            ):
                continue
            line = summary(row)
            if line != previous.get(row["id"]):
                print(line, flush=True)
                previous[row["id"]] = line
        if not active and (first or (mode == "follow" and previous_active)):
            print(
                "\n当前没有正在运行的训练监控或文件传输进程。"
                if not key
                else "\n当前任务没有活动的后台进程。",
                flush=True,
            )
            if mode == "follow":
                print(
                    "正在等待新任务，按 Ctrl+C 可退出查看。"
                    if not key
                    else "正在等待该任务更新，按 Ctrl+C 可退出查看。",
                    flush=True,
                )
        if mode == "once":
            return
        if wait_for_end and not active:
            # An exit can commit between decoding the events and reading active work.
            for ev in db.since(seq, key):
                print(formatted(ev), flush=True)
            if not first:
                print("\n当前监看已结束，请查看上方结果。", flush=True)
            return
        previous_active = active
        first = False
        time.sleep(interval)


def grouped(mode, interval=1):
    """Read per-server event cursors so bursts of completions never fall out of view."""
    servers = list(profiles.load()[1].values())
    views = {}
    previous = {}
    through = {}
    offline_since = {}
    failed = set()
    last = None
    while True:
        active = 0
        live = 0
        for p in servers:
            key = p.scope
            try:
                if key not in views:
                    views[key] = Ledger(profile=p)
                db = views[key]
                rows = db.rows("watch", active=True, limit=None) + db.rows(
                    "transfer", active=True, limit=None
                )
                kinds = {row["kind"] for row in rows}
                missing = (
                    unavailable_workers(db, kinds, offline_since.setdefault(key, {}))
                    if mode != "once"
                    else {kind for kind in kinds if not is_running(db, kind)}
                )
                active += len(rows)
                live += len(kinds - missing)
                lines = {row["id"]: summary(row) for row in rows}
                first = key not in through
                if first:
                    events = list(reversed(db.events()))
                    if mode != "once":
                        events = events[-3:]
                else:
                    events = []
                    seq = through[key]
                    while True:
                        batch = db.since(seq)
                        events.extend(batch)
                        if len(batch) < 200:
                            break
                        seq = batch[-1]["seq"]
                old = previous.get(key, ({}, set()))
                if first or events or old != (lines, missing) or key in failed:
                    print(f"\n[{p.alias}]", flush=True)
                    for event in events:
                        print(formatted(event), flush=True)
                    show_pauses(db, "", first, old[0].keys() - lines.keys(), events)
                    for line in lines.values():
                        print(line, flush=True)
                    if not rows:
                        print("当前没有正在运行的训练监控或文件传输进程。", flush=True)
                    if missing:
                        print("部分后台进程未运行，实际状态待核实。", flush=True)
                previous[key] = (lines, missing)
                through[key] = events[-1]["seq"] if events else through.get(key, 0)
                failed.discard(key)
            except (OSError, sqlite3.Error, ValueError):
                if key not in failed:
                    print(
                        f"[{p.alias}] 本地状态库不可用，请用 doctor 检查。", flush=True
                    )
                failed.add(key)
        if mode == "once" or (mode != "follow" and not live):
            return
        if last is None or time.monotonic() - last >= 30:
            print(
                f"还有 {active} 个任务未完成，请等待。"
                if active
                else "正在等待新任务，按 Ctrl+C 可退出查看。",
                flush=True,
            )
            last = time.monotonic()
        time.sleep(interval)


def main():
    parser = argparse.ArgumentParser(
        prog="sshlab-mcp.sh",
        description="在本终端查看 SSH 训练和传输。默认等待当前任务结束，回车关闭，R 回车刷新。",
        epilog="加 --no-pause 可跳过回车提示。可在命令最前面传 --project 项目标识。管理命令有 projects、project-add --help、servers、add 别名、passwd 别名、test [别名]、use 别名、doctor、index --status、backup --all。Ctrl+C 仅关闭查看器。",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--follow", "-f", action="store_true", help="持续显示新状态和结束记录"
    )
    group.add_argument("--wait", "-w", action="store_true", help="监看至当前任务结束")
    group.add_argument(
        "--once", "-1", action="store_true", help="只显示一次，不等待回车"
    )
    parser.add_argument("id", nargs="?", default="", help="仅显示一个任务或传输编号")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--server", default="", help="只查看指定服务器，不改变默认选择")
    target.add_argument(
        "--all", action="store_true", help="按服务器分组查看本地任务和传输"
    )
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        print("项目  " + projects.current().name, flush=True)
        if args.all:
            if args.id:
                parser.error("单个编号请配合 --server 使用")
            return grouped("follow" if args.follow else "once" if args.once else "wait")
        if args.id:
            check_id(args.id)
        render(
            Ledger(profile=profiles.select(args.server)),
            "follow"
            if args.follow
            else "wait"
            if args.wait
            else "once"
            if args.once
            else "interactive",
            args.id,
        )
    except profiles.ProfileError as exc:
        parser.error(str(exc))
    except ValueError:
        parser.error("未找到任务，请检查 32 位任务编号。")
    except (OSError, sqlite3.Error) as e:
        parser.error(
            f"无法读取本地任务记录（{type(e).__name__}），请检查文件权限后重试。"
        )
    except KeyboardInterrupt:
        print("\n已退出查看，后台任务不受影响。")


if __name__ == "__main__":
    main()
