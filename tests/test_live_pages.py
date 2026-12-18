"""Live pagination is bounded by content, never by a fixed hit or directory cutoff."""

from dataclasses import replace

import pytest

import server
import worker

pytest_plugins = ["test_index"]


def test_more_than_ten_thousand_matches(tree):
    _db, ssh, src = tree
    (src / "big.py").write_bytes(b"needle\n" * 10037)
    more = True
    cursor = ""
    lines = []
    while more:
        r = server.search_files(needle="needle", detail_level="full", cursor=cursor)
        lines.extend(hit["line"] for hit in r["hits"])
        more = r["has_more"]
        cursor = r.get("next_cursor", "")
        assert len(r["hits"]) <= 500 and r["truncated"] == more
    assert r["total"] == 10037 and lines == list(range(1, 10038))
    assert all(op == "search" for op in ssh.calls)


def test_directory_paging_and_invalid_cursor(tree):
    _db, ssh, src = tree
    ssh.profile = replace(ssh.profile, permissions=("READ",))
    names = {f"中文{i:04d}.py" for i in range(761)}
    for n in names:
        (src / n).touch()

    def fetch(cursor=""):
        return server.list_directory("code/MambaIR", cursor=cursor, detail_level="full")

    first = fetch()
    all_names = []
    page = first
    while True:
        all_names.extend(r["name"] for r in page["entries"])
        if not page["has_more"]:
            break
        page = fetch(page["next_cursor"])
    assert len(all_names) == len(set(all_names)) == len(names) == page["total"]
    assert set(all_names) == names
    with pytest.raises(ValueError, match="cursor"):
        fetch("bad")
    (src / "added.py").touch()
    with pytest.raises(ValueError, match="changed"):
        fetch(first["next_cursor"])


def test_changed_match_rejects_stale_cursor(tree):
    _db, _ssh, src = tree
    file = src / "text.py"
    file.write_bytes(b"target old\ntarget next\n")
    r = server.search_files(needle="target", limit=1)
    assert r["has_more"]
    file.write_bytes(b"target new\ntarget next\n")
    with pytest.raises(ValueError, match="changed"):
        server.search_files(needle="target", limit=1, cursor=r["next_cursor"])
    with pytest.raises(ValueError, match="changed"):
        server.search_files(needle="next", limit=1, cursor=r["next_cursor"])
    with pytest.raises(ValueError, match="limit"):
        worker.dispatch("list", path=".", limit=5001)
