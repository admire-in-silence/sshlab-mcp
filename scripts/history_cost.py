"""Compare full materialization with SQLite paging on the same disposable history."""

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def measure(home, count, samples):
    config = home / "sshlab-mcp"
    config.mkdir()
    (config / "projects.toml").write_text(
        f"""[projects.demo]
local_root={json.dumps(home.as_posix())}
remote_root="/srv/demo"
python="/usr/bin/python3"
servers=["lab"]
""",
        encoding="utf8",
    )
    (config / "servers.toml").write_bytes(
        (ROOT / "examples/servers.example.toml").read_bytes()
    )
    os.environ.update(CODEX_HOME=str(home), SSHLAB_MCP_CALL_LOG="off")
    sys.path.insert(0, str(ROOT / "src"))
    import background
    import ledger
    import profiles
    import projects
    import server
    from responses import compact_task, page

    def reference(cursor):
        profile = server.session("lab").profile
        db = ledger.for_profile(profile)
        return {
            "server_id": profile.alias,
            "worker_running": background.alive(db, "transfer"),
            **page(
                [compact_task(r) for r in db.rows("transfer", limit=None)],
                "tasks",
                5,
                cursor,
                "compact",
                5,
                2300,
            ),
        }

    def paged(cursor):
        return server.transfer_status(server_id="lab", limit=5, cursor=cursor)

    with projects.bind(projects.catalog()["demo"]):
        db = ledger.Ledger(profile=profiles.select("lab"))
        with db.write() as c:
            c.executemany(
                """INSERT INTO work(id,kind,params,active,state,detail,due,updated)
                VALUES(?,'transfer',?,0,'complete',?,0,?)""",
                (
                    (
                        f"{i:032x}",
                        '{"direction":"push","remote_path":"demo.bin"}',
                        '{"bytes":1024,"size":1024}',
                        i,
                    )
                    for i in range(count)
                ),
            )
        for label in ("first", "second"):
            results = {reference: [], paged: []}
            cursors = {query: "" for query in results}
            if label == "second":
                for query in results:
                    with ledger.request():
                        cursors[query] = query("")["next_cursor"]
            for i in range(samples + 1):
                rows = []
                for query in list(results) if i % 2 else reversed(results):
                    start = time.perf_counter()
                    with ledger.request():
                        reply = query(cursors[query])
                    elapsed = (time.perf_counter() - start) * 1000
                    if i:
                        results[query].append(elapsed)
                    assert reply["total"] == count and len(reply["tasks"]) == 5
                    rows.append(reply["tasks"])
                assert rows[0] == rows[1]
            print(
                label,
                "rows",
                count,
                "samples",
                samples,
                "median ms",
                {
                    query.__name__: round(statistics.median(values), 2)
                    for query, values in results.items()
                },
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=10000)
    parser.add_argument("--samples", type=int, default=9)
    args = parser.parse_args()
    if args.samples < 1 or args.rows < 10:
        parser.error("need at least 10 rows and one sample")
    with tempfile.TemporaryDirectory(prefix="sshlab-history-") as directory:
        measure(Path(directory).resolve(), args.rows, args.samples)
