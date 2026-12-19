"""Project-bound SSH transport. No credentials in argv or logs."""

import base64
import json
import secrets
import shlex
import threading
import time
import zlib
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

import profiles
import projects
import timings

SOURCE = Path(__file__).with_name("worker.py")
BULK = SOURCE.with_name("bulk.py")
INDEX = SOURCE.with_name("remote_files.py")
END = b"\n.\n"


@contextmanager
def request_slot(profile, op, timeout=20):
    """Bound simultaneous requests even across MCP, foreground CLI and detached workers."""
    import background
    import ledger

    # Use the same OS-backed locking primitive as the on-demand workers. Do not
    # initialize SQLite for every chunk. A closed process releases its lock.
    folder = ledger.directory(profile)
    folder.mkdir(parents=True, exist_ok=True)
    slots = (
        ("status-1", "status-2")
        if op in {"status", "lookup", "jobs"}
        else ("regular-1", "regular-2")
    )
    deadline = time.monotonic() + timeout
    delay = 0.01
    while True:
        for slot in slots:
            with background.file_lock(folder / ("ssh-" + slot + ".lock")) as acquired:
                if acquired:
                    yield
                    return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("SSH busy. Retry later.")
        time.sleep(min(delay, remaining))
        delay = min(delay * 2, 0.15)


def connect(profile):
    import paramiko

    secret = profiles.password(profile)
    client = paramiko.SSHClient()
    try:
        client.load_system_host_keys(str(Path.home() / ".ssh/known_hosts"))
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        client.connect(
            hostname=profile.host,
            port=profile.port,
            username=profile.username,
            password=secret,
            look_for_keys=False,
            allow_agent=False,
            timeout=12,
            auth_timeout=20,
            banner_timeout=15,
            channel_timeout=20,
        )
        key = client.get_transport().get_remote_server_key()
        import hashlib

        from ledger import for_profile

        fingerprint = hashlib.sha256(key.asbytes()).hexdigest()
        db = for_profile(profile)
        with db.db() as c:
            row = c.execute(
                "SELECT host_key FROM servers WHERE scope=?", (profile.scope,)
            ).fetchone()
        if row and not row[0]:
            with db.write() as c:
                c.execute(
                    "UPDATE servers SET host_key=? WHERE scope=? AND (host_key IS NULL OR host_key='')",
                    (fingerprint, profile.scope),
                )
                row = c.execute(
                    "SELECT host_key FROM servers WHERE scope=?", (profile.scope,)
                ).fetchone()
        if not row or row[0] != fingerprint:
            client.close()
            raise RuntimeError(
                "Server identity changed. Verify host manually and use a new alias."
            )
        client.get_transport().set_keepalive(30)
        return client
    except paramiko.BadHostKeyException:
        client.close()
        raise RuntimeError("SSH host key changed. Verify the jump host.") from None
    except paramiko.AuthenticationException:
        client.close()
        raise RuntimeError(
            "SSH authentication failed. Check the Windows credential."
        ) from None
    except (OSError, paramiko.SSHException, ValueError):
        client.close()
        raise RuntimeError(
            "SSH unavailable. Check network, known_hosts and servers.toml."
        ) from None


# The interpreter exits on EOF or loss of its PTY. Never install files on the server.
BOOT = """
import sys,zlib,base64,json
def read():
    parts=[]
    while True:
        s=sys.stdin.buffer.readline()
        if not s: raise SystemExit()
        if s.strip()==b".": break
        parts.append(s.strip())
    wire=b"".join(parts)
    if wire[:1]==b"!":
        head,body=wire[1:].split(b":",1)
        req=json.loads(base64.b64decode(head))
        req["data"]=body.decode()
        return json.dumps(req).encode()
    return zlib.decompress(base64.b64decode(wire))
def send(data):
    item=data.get("data")
    if isinstance(item,dict) and "sha" in item and "data" in item and len(item["data"])>8192:
        value=item["data"]
        if len(zlib.compress(value[:8192].encode(),1))>5600:
            del item["data"]
            print(tag+"!"+base64.b64encode(json.dumps(data).encode()).decode()+":"+value,flush=True)
            return
    print(tag+base64.b64encode(zlib.compress(json.dumps(data).encode(),1)).decode(), flush=True)
tag=sys.argv[1]
print(tag+"READY",flush=True)
exec(compile(read(),"<ssh-workspace>","exec"),globals())
_remote_files={}
exec(compile(read(),"<file-index>","exec"),_remote_files)
bulk={}
exec(compile(read(),"<file-transfer>","exec"),bulk)
files=bulk["Files"](BASE,"remote")
send({"ready":True})
while True:
    try:
        request=json.loads(read())
        if request["op"]=="bulk":
            if Path.cwd()!=BASE or BASE.resolve()!=BASE: raise ValueError("Wrong workspace")
            del request["op"]
            send({"data":files.handle(**request)})
        else:
            send({"data":dispatch(**request)})
    except Exception as e: send({"error":type(e).__name__+": "+str(e)[:500]})
"""


def pack(data):
    encoded = base64.b64encode(zlib.compress(data, 1))
    return b"\n".join(encoded[i : i + 1800] for i in range(0, len(encoded), 1800)) + END


def frame(op, params):
    req = dict(op=op, **params)
    data = req.get("data", "")
    if (
        op == "bulk"
        and len(data) > 8192
        and len(zlib.compress(data[:8192].encode(), 1)) > 5600
    ):
        del req["data"]
        payload = (
            b"!" + base64.b64encode(json.dumps(req).encode()) + b":" + data.encode()
        )
        return (
            b"\n".join(payload[i : i + 1800] for i in range(0, len(payload), 1800))
            + END
        )
    return pack(json.dumps(req).encode())


def worker_sources(profile):
    """Transmit only the remote policy, never local paths or credentials."""
    project = projects.require(profile.project)
    root = project.target(profile.alias)[0]
    jobs = project.runs + "/sshlab_mcp/" + profile.scope
    common = f"POLICY = {project.remote_rules()!r}\n".encode()
    worker = (
        common
        + SOURCE.read_bytes()
        + f"\nBASE=Path({root!r})\nJOBS={jobs!r}\n".encode()
    )
    return worker, common + INDEX.read_bytes(), common + BULK.read_bytes()


@lru_cache(maxsize=4)
def worker_frames(worker, index, bulk):
    """Reuse only byte-identical helper programs and policy, never request data."""
    return b"".join(pack(code) for code in (worker, index, bulk))


class Workspace:
    def __init__(self, profile):
        self.profile = profile
        self.client = None
        self.lock = threading.RLock()

    def close(self):
        if self.client:
            self.client.close()
            self.client = None

    def line(self, timeout):
        deadline = time.monotonic() + timeout
        buf = bytearray()
        start = -1
        while len(buf) < 8_000_000:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError()
            self.channel.settimeout(left)
            chunk = self.channel.recv(65536)
            if not chunk:
                raise EOFError()
            old = len(buf)
            buf.extend(chunk)
            if start < 0:
                start = buf.find(self.tag, max(0, old - len(self.tag)))
            if start >= 0 and (end := buf.find(b"\n", max(old, start))) >= 0:
                return bytes(buf[start + len(self.tag) : end]).strip()
        raise ValueError("excess output")

    @timings.stage("ssh_connect_ms")
    def start(self):
        self.close()
        self.client = connect(self.profile)
        self.channel = self.client.get_transport().open_session(timeout=20)
        self.channel.settimeout(20)
        timer = threading.Timer(20, self.client.close)
        timer.daemon = True
        timer.start()
        try:
            self.channel.get_pty(term="dumb", width=2048, height=40)
            self.channel.invoke_shell()
        finally:
            timer.cancel()
        self.tag = ("WS" + secrets.token_hex(12) + "_").encode()
        self.channel.settimeout(12)
        # Wait for login and a responsive shell before sending data.
        self.channel.sendall(
            b"printf '\n%s%s\n' '" + self.tag[:12] + b"' '" + self.tag[12:] + b"OK'\n"
        )
        if self.line(25) != b"OK":
            raise RuntimeError("SSH prompt unavailable")
        code = base64.b64encode(BOOT.encode()).decode()
        command = (
            "stty -echo && cd -- "
            + shlex.quote(self.profile.root)
            + " && exec "
            + shlex.quote(self.profile.python)
            + " -IBu -c "
            + shlex.quote("import base64;exec(base64.b64decode('" + code + "'))")
            + " "
            + self.tag.decode()[:12]
            + "''"
            + self.tag.decode()[12:]
        )
        self.channel.sendall((command + "\n").encode())
        if self.line(15) != b"READY":
            raise RuntimeError("Remote Python unavailable")
        self.channel.sendall(worker_frames(*worker_sources(self.profile)))
        if not self.response(12).get("ready"):
            raise RuntimeError("Remote helper unavailable")

    def response(self, timeout):
        line = self.line(timeout)
        if line.startswith(b"!"):
            header, body = line[1:].split(b":", 1)
            result = json.loads(base64.b64decode(header, validate=True))
            result["data"]["data"] = body.decode("ascii")
            return result
        return json.loads(zlib.decompress(base64.b64decode(line, validate=True)))

    def call(self, op, **params):
        with self.lock:
            profile = profiles.select(self.profile.alias, self.profile.scope)
            if profile.project != self.profile.project:
                raise projects.ProjectError("项目已变更，请重新确认工作区。")
            if op in ("scan", "confirm", "tracked"):
                profile.require("INDEX")
            elif op == "get" and params.get("source"):
                profile.require("SYNC", "READ")
            elif (
                op
                in (
                    "inspect",
                    "get",
                    "read",
                    "search",
                    "slices",
                    "artifacts",
                    "snapshot",
                    "list",
                    "jobs",
                    "lookup",
                )
                or op == "status"
                and not params.get("stop")
            ):
                profile.require("READ")
            elif op in ("put", "hash"):
                profile.require("SYNC", "READ")
            elif op == "start":
                profile.require("EXECUTE", "READ")
            elif op == "status" and params.get("stop"):
                profile.require("EXECUTE")
            elif op == "bulk":
                profile.require("UPLOAD" if params.get("write") else "DOWNLOAD")
            elif op != "health":
                raise ValueError("Unknown workspace operation")
            with request_slot(profile, op):
                current = profiles.select(profile.alias, profile.scope)
                if current.permissions != profile.permissions:
                    raise profiles.ProfileError("服务器权限已变更，请重新发起请求。")
                return self._request(op, params)

    @timings.stage("remote_ms")
    def _request(self, op, params):
        try:
            if (
                not self.client
                or not self.client.get_transport().is_active()
                or self.channel.closed
            ):
                self.start()
            self.channel.settimeout(30)
            self.channel.sendall(frame(op, params))
            result = self.response(75)
        except Exception as exc:
            self.close()
            if isinstance(exc, (profiles.ProfileError, RuntimeError)):
                raise
            raise RuntimeError(
                f"SSH interruption ({type(exc).__name__}). Verify state before retrying."
            ) from None
        if "error" in result:
            raise ValueError(result["error"])
        return result["data"]
