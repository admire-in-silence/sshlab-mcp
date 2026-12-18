"""Reproducible offline tool payload measurements. Requires tiktoken for this script only."""

import base64
import json
import os
import sys
import time
from pathlib import Path
from statistics import median

import tiktoken

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import transport
from bulk import BLOCK
from responses import compact_job, compact_task, page, payload, version
from structure import encode


def examples():
    history = []
    for i in range(50):
        key = f"{i:032x}"
        path = "src"
        cmd = [
            "/opt/vision/bin/python",
            "-Bu",
            "/srv/vision/src/train.py",
            "-opt",
            "configs/train/small-demo.yml",
        ]
        item = {
            "job_id": key,
            "server_id": "lab",
            "command": cmd,
            "gpus": "0",
            "started": 1766454300 + i,
            "log": f"/srv/vision/jobs/sshlab_mcp/lab-{'f' * 24}/{key}/output.log",
            "cwd": path,
            "pid": 5155 + i,
            "ticks": str(1234571 + i),
            "state": "finished",
            "returncode": 0,
            "ended": 1766454400 + i,
        }
        history.append(item)
    status = dict(history[0], state="running")
    status.pop("returncode")
    status.pop("ended")
    status["tail"] = (
        "\n".join(
            f"[epoch: 5, iter: {i * 100:,}, lr:(2e-4,)] [eta: 1:10:00] l_pix: 0.0146"
            for i in range(200)
        )
    )[-8192:]
    yield (
        "job_list",
        history,
        page(
            [compact_job(row) for row in history],
            "result",
            0,
            "",
            "compact",
            5,
            2000,
            "live",
        ),
    )
    yield "job_status", status, compact_job(status)
    monitors = [
        {
            "id": job["job_id"],
            "active": False,
            "kind": "watch",
            "state": "succeeded",
            "params": {"interval": 60},
            "detail": {
                "gpus": "0",
                "started": job["started"],
                "ended": job["ended"],
                "checked_at": job["ended"] + 1,
                "returncode": 0,
            },
            "due": job["ended"],
            "updated": job["ended"],
        }
        for job in history
    ]
    yield (
        "monitor_status",
        {"tasks": monitors},
        page([compact_task(m) for m in monitors], "tasks", 0, "", "compact", 5, 1800),
    )
    transfer = [
        dict(
            m,
            kind="transfer",
            state="complete",
            params={
                "source": [100, 255, 1114135, 172747485923893, 1734539409909],
                "server_scope": "lab-" + "f" * 24,
                "local_path": "downloaded/lab/run/model.pth",
                "remote_path": "incoming/model.pth",
                "direction": "pull",
                "sha256": "e" * 64,
            },
            detail={
                "sha256": "e" * 64,
                "size": 1114135,
                "bytes": 1114135,
                "phase": "complete",
                "checked": 1114135,
            },
        )
        for m in monitors
    ]
    yield (
        "transfer_status",
        {"tasks": transfer},
        page([compact_task(m) for m in transfer], "tasks", 0, "", "compact", 5, 2300),
    )


def measured_responses():
    """Compare a single raw baseline with the full returned SDK object, including hints."""
    for name, baseline, body in examples():
        body.setdefault("server_id", "lab")
        body.setdefault("project_id", "vision")
        if name in ("monitor_status", "transfer_status"):
            body["worker_running"] = False
            baseline.update(server_id="lab", worker_running=False)
            if name == "monitor_status":
                body["notifications"] = []
                baseline["notifications"] = []
        body.setdefault("source", "live")
        body.setdefault("has_more", False)
        body.setdefault("truncated", False)
        if "snapshot_version" not in body:
            body["snapshot_version"] = version(body)
        full = payload(name, body, "2025-11-25").model_dump_json(
            by_alias=True, exclude_none=True
        )
        yield name, encode(baseline), full


def main():
    enc = tiktoken.get_encoding("o200k_base")
    for name, x, y in measured_responses():
        print(
            name,
            len(x),
            len(y),
            len(enc.encode(x)),
            len(enc.encode(y)),
            round(100 - 100 * len(y) / len(x), 2),
            round(100 - 100 * len(enc.encode(y)) / len(enc.encode(x)), 2),
        )
        if name in ("job_list", "job_status"):
            assert len(y) <= len(x) * (0.10 if name == "job_list" else 0.15)
    for n in (1, 2, 4):
        data = base64.b64encode(os.urandom(n * BLOCK)).decode()
        for mode in ("legacy", "v21"):
            samples = []
            for _ in range(7):
                then = time.perf_counter()
                options = {"action": "append", "data": data}
                item = (
                    transport.frame("bulk", options)
                    if mode == "v21"
                    else transport.pack(json.dumps(dict(op="bulk", **options)).encode())
                )
                samples.append(1000 * (time.perf_counter() - then))
            print(n, mode, round(median(samples), 2), len(item))


if __name__ == "__main__":
    main()
