import json
import os

import pytest

import indexing as idx
import ledger
import profiles
import remote_files
import server
import structure
import worker


class Fake:
    def __init__(self):
        self.profile = profiles.Profile("lab", "example.invalid", 22, "test")
        self.calls = []
        self.before = None

    def call(self, op, **kw):
        self.calls.append(op)
        if self.before:
            self.before(op, kw)
        return worker.dispatch(op, **kw)


@pytest.fixture
def tree(tmp_path, monkeypatch):
    remote = tmp_path / "mock"
    source = remote / "code/MambaIR"
    source.mkdir(parents=True)
    monkeypatch.chdir(remote)
    monkeypatch.setattr(worker, "BASE", remote)
    ssh = Fake()
    profiles.register(ssh.profile)
    monkeypatch.setattr(server, "session", lambda _: ssh)
    return ledger.Ledger(profile=ssh.profile), ssh, source


def test_baseline(tree):
    db, ssh, src = tree
    p = src / "中文.py"
    p.write_text("def f(x):return x")
    (src / "x.py").write_text("???")
    data = src / "basicsr/data"
    data.mkdir(parents=True)
    (data / "one.py").write_text("pass")
    (data / "image.png").write_bytes(b"")
    (data / "bad").mkdir()
    (data / "bad/b.py").touch()
    assert idx.refresh(db, ssh, "mambair")["complete"]
    assert idx.workspace(db, "mambair")["entries"] == 6
    assert not idx.changes(db)
    with db.db() as c:
        assert json.loads(
            c.execute(
                "SELECT structure FROM file_index WHERE relative_path LIKE '%/x.py'"
            ).fetchone()[0]
        )["parse_error"]
    p.write_text("def f(x):return x+1")
    assert idx.refresh(db, ssh, "mambair")["changes"] == 1
    row = idx.changes(db)[0]
    assert row["kind"] == "MODIFIED" and json.loads(row["summary"])[0]["name"] == "f"
    assert idx.alerts(db, "a") and not idx.alerts(db, "a") and idx.alerts(db, "b")
    p.rename(src / "new.py")
    assert idx.refresh(db, ssh, "mambair")["changes"] == 1
    assert idx.changes(db)[0]["kind"] == "RENAMED"
    (src / "new.py").unlink()
    assert idx.refresh(db, ssh, "mambair")["changes"] == 1
    assert idx.changes(db)[0]["kind"] == "DELETED"
    assert idx.refresh(db, ssh, "mambair")["changes"] == 0


def test_deep_chinese_directory_and_response_budget(tree):
    db, ssh, src = tree
    nested = src
    for n in range(16):
        nested = nested / ("中文长目录名称示例" + str(n).zfill(3) + "_segment")
    nested.mkdir(parents=True)
    filename = nested / "入口.py"
    filename.write_text("def entry():pass")
    relative = filename.relative_to(worker.BASE).as_posix()
    assert len(relative) > 300
    idx.configure(db, "mambair", rules={"max_response_size": 2048, "max_files": 4})
    result = idx.refresh(db, ssh, "mambair")
    for _ in range(10):
        if result["complete"]:
            break
        result = idx.refresh(db, ssh, "mambair", cursor=result["next_cursor"])
    assert result["complete"] and result["scanned"] == 18
    assert server.search_symbols("entry", source="cache")["hits"][0]["path"] == relative
    assert not idx.changes(db)


def test_pages(tree):
    db, ssh, src = tree
    for i in range(755):
        (src / f"f{i:04d}.py").touch()
    idx.configure(db, "mambair", rules={"max_files": 200, "hash_small": False})
    r = idx.refresh(db, ssh, "mambair")
    assert r["has_more"] and not r["complete"] and not idx.changes(db)
    for _ in range(3):
        r = idx.refresh(db, ssh, "mambair", cursor=r["next_cursor"])
    assert r["complete"] and r["scanned"] == 756
    (src / "f0000.py").unlink()
    r = idx.refresh(db, ssh, "mambair")
    assert r["has_more"] and not idx.changes(db)

    def fail(op, q):
        raise ConnectionError

    ssh.before = fail
    bad = idx.refresh(db, ssh, "mambair", cursor=r["next_cursor"])
    assert bad["status"] == "unknown" and not any(
        r["kind"] == "DELETED" for r in idx.changes(db)
    )
    ssh.before = None
    for _ in range(3):
        r = idx.refresh(db, ssh, "mambair", cursor=r["next_cursor"])
    assert r["complete"] and idx.changes(db)[0]["kind"] == "DELETED"


@pytest.mark.parametrize("mode", ["race", "permission"])
def test_interrupted(tree, mode):
    db, ssh, src = tree
    p = src / "x.py"
    p.write_text("pass")
    idx.refresh(db, ssh, "mambair")
    p.unlink()

    def fail(op, q):
        if op == "confirm":
            if mode == "race":
                p.write_text("pass")
            else:
                raise PermissionError()

    ssh.before = fail
    assert not idx.refresh(db, ssh, "mambair")["complete"]
    assert idx.workspace(db, "mambair")["entries"] == 2
    assert not any(r["kind"] == "DELETED" for r in idx.changes(db))


def test_filters(tree):
    db, _ssh, _src = tree
    for name in ("../outside", "/tmp/other", "foo/.git", "C:/test", "foo//bar"):
        with pytest.raises(ValueError):
            idx.configure(db, "demo", name)
    assert not remote_files.allowed(
        "code/MambaIR/basicsr/data/private/foo.py", False, "custom", {}
    )
    fields = structure.parse(
        "demo.yml", b"train:\n  optim_g:\n    lr: 1e-4\npassword: del\n"
    )
    assert len(fields["fields"]) == 1
    assert next(iter(structure.find(fields, "learning_rate", "config")))["line"] == 3


def test_single(tree):
    db, ssh, src = tree
    idx.configure(db, "one", "code/MambaIR/abc.py", {"single": True})
    assert idx.refresh(db, ssh, "one")["complete"]
    (src / "abc.py").write_text("a=4")
    assert idx.refresh(db, ssh, "one")["changes"] == 1
    assert idx.changes(db)[0]["kind"] == "ADDED"


def test_links(tree):
    db, ssh, src = tree
    (src / "abc.py").write_text("a=4")
    try:
        os.symlink(src / "abc.py", src / "link.py")
    except OSError:
        # Windows symlink creation needs Developer Mode. Simulate its path predicate.
        from unittest.mock import patch

        with patch.object(type(src), "is_symlink", lambda s: s.name == "abc.py"):
            assert idx.refresh(db, ssh, "mambair")["scanned"] == 1
    else:
        assert idx.refresh(db, ssh, "mambair")["scanned"] == 2
