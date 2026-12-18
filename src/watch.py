"""Per-job checks with terminal state and notification recorded in one transaction."""

import math
import re
import time

from ledger import check_id

DEFAULT_INTERVAL = 60


def validate(interval):
    if not 15 <= interval <= 86400:
        raise ValueError("Choose 15 to 86400 seconds")


def watch(db, job_id, interval=None):
    check_id(job_id)
    if interval is not None:
        validate(interval)
    if interval is None:
        try:
            old = db.get(job_id, "watch")
        except ValueError:
            pass
        else:
            return db.enqueue(job_id, "watch", old["params"])
    return db.enqueue(
        job_id,
        "watch",
        {
            "interval": interval if interval is not None else DEFAULT_INTERVAL,
            "mode": "auto" if interval is None else "fixed",
        },
    )


def retry(count):
    return (15, 30, 60, 120, 300)[min(4, max(0, count - 1))]


def interval_for(age, eta):
    if age < 120:
        return 15
    if eta is None:
        return 60 if age < 600 else 120 if age < 3600 else 300
    for boundary, seconds in ((120, 15), (600, 30), (1800, 60), (7200, 120)):
        if eta <= boundary:
            return seconds
    return 300


_COUNTERS = (
    ("iter", re.compile(r"\biter\s*:\s*([\d,]+)", re.IGNORECASE)),
    (
        "total_iter",
        re.compile(r"(?:\biters|\btotal_iter)\s*:\s*([\d,]+)", re.IGNORECASE),
    ),
    ("epoch", re.compile(r"\bepoch\s*:\s*([\d,]+)", re.IGNORECASE)),
)
_ETA = re.compile(r"eta:\s*(?:(\d+)\s+days?,\s*)?(\d+):(\d+):(\d+)", re.IGNORECASE)
_VALUES = re.compile(
    r"\b(psnr|ssim|lr|loss|l_\w+)\s*[:=]\s*\(?\s*([-+\d.eE]+)", re.IGNORECASE
)


def parse_metrics(text):
    result = {}
    for line in text.splitlines():
        for k, pattern in _COUNTERS:
            m = pattern.search(line)
            if m and m[1].strip(","):
                result[k] = int(m[1].replace(",", ""))
        m = _ETA.search(line)
        if m:
            result["eta_seconds"] = (
                int(m[1] or 0) * 86400 + int(m[2]) * 3600 + int(m[3]) * 60 + int(m[4])
            )
        for key, value in _VALUES.findall(line):
            try:
                x = float(value)
                if math.isfinite(x):
                    result[key.lower()] = x
            except ValueError:
                pass
    return result


def parsed_lines(text):
    return [row for line in text.splitlines() if (row := parse_metrics(line))]


def observations(text, previous=None):
    return _observations(parsed_lines(text), previous)


def _observations(rows, previous=None):
    """Associate validation fields with the last observed step, never a later one."""
    current = previous
    bucket = {}
    for row in rows:
        if "iter" in row and current != row["iter"]:
            if bucket:
                yield bucket
            bucket = {}
            current = row["iter"]
        bucket.update(row)
        if current is not None:
            bucket["iter"] = current
    if bucket:
        yield bucket


def latest_metrics(text, previous=None):
    """Never display an earlier validation or loss as belonging to the latest step."""
    return _latest(parsed_lines(text), previous)


def _latest(rows, previous=None):
    metrics = dict(previous or {})
    for observation in _observations(rows, metrics.get("iter")):
        if "iter" in observation and observation["iter"] != metrics.get("iter"):
            metrics = {k: v for k, v in metrics.items() if k in ("epoch", "total_iter")}
        metrics.update(observation)
    return metrics


def schedule(previous, status, now, *, rows=None):
    if rows is None:
        rows = parsed_lines(status.get("tail", ""))
    old = previous.get("metrics", {})
    current = _latest(rows)
    if current.get("iter", 0) < old.get("iter", 0) and "iter" in current:
        previous, old = {}, {}
    if status.get("log_skipped"):
        old = {}
    metrics = _latest(rows, old) if old else current
    last = previous.get("last_progress")
    delta = now - last if last else 0
    fresh = "iter" in current and current["iter"] != old.get("iter")
    eta = previous.get("smoothed_eta")
    speed = previous.get("iterations_per_second")
    if eta is not None:
        eta = max(0, eta - max(0, now - previous.get("checked_at", now)))
    if fresh:
        if delta > 0 and "iter" in old:
            sample = (metrics["iter"] - old["iter"]) / delta
            if sample > 0:
                speed = 0.6 * sample + 0.4 * (speed or sample)
        last = now
        raw = current.get("eta_seconds")
        if raw is None and speed and metrics.get("total_iter", 0) > current["iter"]:
            raw = (metrics["total_iter"] - current["iter"]) / speed
        if raw is not None:
            eta = raw if eta is None else 0.65 * raw + 0.35 * eta
    if (
        not last
        or now - last > max(300, previous.get("effective_interval", 0) * 3)
        or (eta == 0 and now - last > 120)
    ):
        eta = None
    age = max(0, now - status.get("started", now))
    wanted = interval_for(age, eta)
    prior = previous.get("effective_interval")
    if (
        prior
        and prior != wanted
        and age >= 120
        and previous.get("pending_interval") != wanted
        and (eta is None or eta > 120)
    ):
        actual = prior
    else:
        actual = wanted
    return {
        "metrics": metrics,
        "iterations_per_second": speed,
        "last_progress": last,
        "smoothed_eta": round(eta) if eta is not None else None,
        "eta_confidence": "recent" if eta is not None else "unavailable",
        "effective_interval": actual,
        "pending_interval": wanted,
    }


def check(db, ssh, row):
    job = row["id"]
    prev = row["detail"]
    status = ssh.call(
        "status", job_id=job, size=16384, log_cursor=prev.get("log_cursor", {})
    )
    if status["job_id"] != job:
        raise ValueError("Mismatched job ID")
    now = time.time()
    rows = parsed_lines(status.get("tail", ""))
    info = schedule(prev, status, now, rows=rows)
    if "log_cursor" in status:
        info["log_cursor"] = status["log_cursor"]
    if status.get("log_skipped") or prev.get("log_skipped"):
        info["log_skipped"] = True
    if row["params"].get("mode", "fixed") == "fixed":
        info["effective_interval"] = row["params"]["interval"]
    info.update(checked_at=now, started=status.get("started"), gpus=status.get("gpus"))
    state = status["state"]

    def persist(c):
        if c.execute(
            "SELECT 1 FROM submissions WHERE remote_task_id=?", (job,)
        ).fetchone():
            import experiments
            import training

            training.observe(c, status)
            step = (
                prev.get("metrics", {}).get("iter")
                if not status.get("log_skipped")
                else None
            )
            for observation in _observations(rows, step):
                experiments.metrics(c, job, observation)

    def save(state, **kwargs):
        return db.record(
            job, state, info, revision=row["revision"], hook=persist, **kwargs
        )

    recovered = (
        prev.get(
            "unconfirmed", max(prev.get("retries", 0), prev.get("unknown_count", 0))
        )
        >= 3
    )
    if state == "finished":
        rc = status["returncode"]
        if type(rc) is not int:
            raise ValueError("Invalid exit code")
        name = "succeeded" if rc == 0 else "stopped" if rc < 0 else "failed"
        title = {
            "succeeded": "训练进程正常结束",
            "stopped": "训练进程已终止",
            "failed": "训练进程异常退出",
        }[name]
        info.update(returncode=rc, ended=status.get("ended"))
        jobs = db.profile.jobs if db.profile else "runs/sshlab_mcp"
        body = (
            "连接已恢复。" if recovered else ""
        ) + f"GPU {info['gpus']}　退出码 {rc}。日志 {jobs}/{job}/output.log"
        if save(name, finish=True, event=("exit", title, body)) and db.profile:
            with db.db() as c:
                tracked = c.execute(
                    "SELECT 1 FROM experiments WHERE training_task_id=?", (job,)
                ).fetchone()
            if tracked:
                try:
                    import experiments
                    import indexing

                    entries = experiments.collect(db, ssh, job, incremental=True)
                    indexing.points(
                        db, [{"entry": e} for e in entries], "artifacts", True
                    )
                except Exception:  # noqa: BLE001 -- retain verified terminal state on collection failure
                    db.operation("experiment_collect", job, "refresh_required")
    elif state == "running":
        event = (
            ("recovered", "训练状态已恢复", "已确认进程仍在运行。")
            if recovered
            else None
        )
        save(state, delay=info["effective_interval"], event=event)
    else:
        count = prev.get("unconfirmed", prev.get("unknown_count", 0)) + 1
        info.update(
            unknown_count=count, unconfirmed=count, effective_interval=retry(count)
        )
        event = (
            ("unknown", "训练状态待核实", "连续三次未确认进程或退出码。仍在检查。")
            if count == 3
            else None
        )
        save("unknown", delay=retry(count), event=event)


def formatted(item):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(item["created"]))
    line = f"[{stamp}] [{item['title']}] {item['id']}  {item['message']}"
    return "".join(c if c.isprintable() else " " for c in line)


def notify(db, send=None, kind="watch"):
    for item in reversed(db.events(waiting=True, kind=kind)):
        try:
            if send:
                send(item["title"], item["message"])
            else:
                with (db.folder / "terminal.log").open(
                    "a", encoding="utf-8", newline="\n"
                ) as out:
                    prefix = f"[{db.profile.alias}] " if db.profile else ""
                    print(prefix + formatted(item), file=out, flush=True)
            delivery = "terminal_log"
        except OSError:
            delivery = "journal_only"
        db.delivered(item["seq"], delivery)
