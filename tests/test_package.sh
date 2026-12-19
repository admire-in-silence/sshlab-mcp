#!/usr/bin/env bash
# Run prepack in a fresh source copy, leaving the developer's runtime intact.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
mkdir -p .cache
cache="$(cd .cache && pwd -P)"
work="$(mktemp -d "$cache/sshlab-package.XXXXXXXX")"
cleanup_package_test() {
    local target
    target="$(cd -- "$work" && pwd -P)" || return
    if [[ "$target" == "$cache"/sshlab-package.???????? && "$target" == "$work" ]]; then
        rm -r -- "$target"
    fi
}
trap cleanup_package_test EXIT
pkg="$work/dsh/sshlab-mcp"
mkdir -p "$pkg" "$work/src"
cp -R requirements "$work/"
cp src/*.py "$work/src/"
cp -R dsh/sshlab-mcp/{*.js,*.mjs,*.json,*.yml,locale,icon.svg,LICENSE,NOTICE,README.md} "$pkg/"
printf 'exclude' > "$work/src/test-diagnostic.log"
(
    cd "$pkg"
    for script in *.js *.mjs; do node --check "$script"; done
    npm pack --offline --silent
)
.venv/Scripts/python.exe -IB -X utf8 - "$pkg" <<'PY'
import json
import sys
import tarfile
from pathlib import Path

pkg = Path(sys.argv[1])
meta = json.loads((pkg / "package.json").read_text("utf8"))
archive = pkg / f"{meta['name']}-{meta['version']}.tgz"
with tarfile.open(archive) as files:
    names = {m.name.removeprefix("package/") for m in files if m.isfile()}
    required = {"setup-lock.mjs", "bootstrap.mjs", "index.js", "client.js",
                "cordis.patch.yml", "locale/en.json", "locale/zh.json", "icon.svg"}
    assert required <= names, required - names
    runtime = {name for name in names if name.startswith("runtime/")}
    modules = {"runtime/src/" + f.name for f in Path("src").glob("*.py")}
    lock = "runtime/requirements/requirements-lock.txt"
    assert runtime == modules | {lock}, runtime ^ (modules | {lock})
    data = files.extractfile("package/" + lock).read()
    assert data == Path("requirements/requirements-lock.txt").read_bytes()
    assert not any(name in data for name in (b"pytest==", b"ruff==", b"tiktoken=="))
    print(f"OK  {archive.name}, {len(modules)} Python modules, {len(data.splitlines())} runtime pins")
PY
