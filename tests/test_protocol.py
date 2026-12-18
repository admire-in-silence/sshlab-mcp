"""Exercise the real SSH application protocol over isolated local process pipes."""

import hashlib
import os
import subprocess
import sys

import pytest

import bulk
import indexing
import ledger
import profiles
import transfers
import transport


class PipeEndpoint(transport.Workspace):
    """Keep real request framing, worker and response parser. Only replace the SSH channel."""

    def __init__(self, root):
        super().__init__(profiles.Profile("pipe", "example.invalid", 22, "test"))
        self.root = root
        self.process = None
        self.after_reply = None
        self.sent_fast = False
        self.received_fast = False

    def start(self):
        self.close()
        self.tag = b"LOCAL_PIPE_"
        self.process = subprocess.Popen(
            [sys.executable, "-IBu", "-c", transport.BOOT, self.tag.decode()],
            cwd=self.root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert self.line(5) == b"READY"
        main, index, bulk_src = transport.worker_sources(self.profile)
        worker = main + b"\nBASE=Path.cwd()\n"
        self.send(
            b"".join(
                transport.pack(data)
                for data in [
                    worker,
                    index,
                    bulk_src,
                ]
            )
        )
        assert self.response(5) == {"ready": True}

    def send(self, data):
        self.process.stdin.write(data)
        self.process.stdin.flush()

    def line(self, timeout):
        line = self.process.stdout.readline(8_000_000)
        assert line.startswith(self.tag) and line.endswith(b"\n"), line[:80]
        data = line[len(self.tag) :].rstrip()
        self.received_fast |= data.startswith(b"!")
        return data

    def call(self, op, **kw):
        if not self.process:
            self.start()
        data = transport.frame(op, kw)
        self.sent_fast |= data.startswith(b"!")
        self.send(data)
        reply = self.response(10)
        if "error" in reply:
            raise ValueError(reply["error"])
        if self.after_reply:
            self.after_reply(kw)
        return reply["data"]

    def close(self):
        proc = self.process
        if not proc:
            return
        self.process = None
        proc.stdin.close()
        try:
            assert proc.wait(timeout=10) == 0
        finally:
            proc.stdout.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)


@pytest.mark.parametrize("mib", [1, 2, 4])
def test_end_to_end(tmp_path, mib):
    local, remote = tmp_path / "local", tmp_path / "remote"
    remote.mkdir()
    ssh = PipeEndpoint(remote)
    db = ledger.Ledger(tmp_path / "database", profile=ssh.profile)
    name = "uploads/临时-模型.pth"
    source = "04_数据/upload_bundle/临时-模型.pth"
    download = "06_实验/remote_results/pipe/验证.pth"
    payload = os.urandom(mib * bulk.BLOCK + 9173)
    h = hashlib.sha256(payload).hexdigest()
    (local / source).parent.mkdir(parents=True)
    (local / source).write_bytes(payload)

    def begin(path, direction):
        args = {
            "local_path": path,
            "remote_path": name,
            "direction": direction,
            "chunk_mib": mib,
            "sha256": h,
            "root": local,
        }
        p = transfers.preview(ssh, **args)
        assert p["action"] == "create"
        return transfers.enqueue(db, ssh, transfer_id=p["transfer_id"], **args)

    try:
        task = begin(source, "push")
        key = task["id"]

        def pause_after_append(kw):
            if kw.get("action") == "append":
                db.suspend(key, "transfer")
                ssh.after_reply = None

        ssh.after_reply = pause_after_append
        with pytest.raises(transfers.Paused):
            transfers.run(db, ssh, task, local)
        assert db.get(key)["state"] == "paused"
        assert bulk.fragment(remote / name, key).stat().st_size == mib * bulk.BLOCK
        assert not (remote / name).exists()
        ssh.close()
        # Lose process memory and the in-flight chunk's local acknowledgement.
        db = ledger.Ledger(tmp_path / "database", profile=ssh.profile)
        task = db.enqueue(key, "transfer", task["params"])

        def lose_publish(kw):
            if kw.get("action") == "publish":
                ssh.after_reply = None
                ssh.close()
                raise ConnectionError("publication acknowledgement lost")

        ssh.after_reply = lose_publish
        with pytest.raises(ConnectionError):
            transfers.run(db, ssh, task, local)
        assert db.get(key)["state"] == "publishing"
        assert (remote / name).read_bytes() == payload
        assert not bulk.fragment(remote / name, key).exists()
        final_stamp = bulk.fingerprint(remote / name)
        transfers.run(db, ssh, db.get(key), local)
        assert bulk.fingerprint(remote / name) == final_stamp
        assert db.get(key)["detail"]["sha256"] == h and not db.get(key)["active"]
        with db.db() as c:
            chunks = c.execute(
                "SELECT offset,length,sha256 FROM transfer_chunks WHERE transfer_id=? ORDER BY offset",
                (key,),
            ).fetchall()
            assert len(chunks) == 2
            for offset, length, sha in chunks:
                assert (
                    sha == hashlib.sha256(payload[offset : offset + length]).hexdigest()
                )
        assert transfers.verify(db, ssh, key, local)["verified"]
        assert indexing.refresh(db, ssh, "uploads")["complete"]
        assert indexing.workspace(db, "uploads")["entries"] == 1
        task = begin(download, "pull")
        transfers.run(db, ssh, task, local)
        result = transfers.verify(db, ssh, task["id"], local)
        assert (
            result["verified"]
            and result["source_sha256"] == result["target_sha256"] == h
        )
        assert (local / download).read_bytes() == payload
        assert ssh.sent_fast and ssh.received_fast
        assert db.integrity() and not db.pending("transfer")
        assert not list(tmp_path.rglob("*.part"))
    finally:
        ssh.close()
