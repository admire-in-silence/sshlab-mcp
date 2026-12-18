"""Local-only structured source indexing. No execution, object construction or arbitrary YAML tags."""

import ast
import difflib
import hashlib
import json
import re
from pathlib import PurePosixPath

from bounded import ByteCache

SECRET = re.compile(
    r"(?i)(password|passwd|secret|api[_-]?key|private[_-]?key|access[_-]?token|credential)"
)
ALIASES = {
    "dataset": ("datasets.",),
    "dataset_path": ("dataroot", "dataset_path", "meta_info_file", "manifest"),
    "image_size": ("gt_size", "img_size", "image_size", "patch_size"),
    "batch_size": ("batch_size",),
    "learning_rate": (".lr", "learning_rate"),
    "optimizer": ("optim_", "optimizer"),
    "scheduler": ("scheduler",),
    "loss": ("_opt.", "loss"),
    "validation": ("val.",),
    "checkpoint": ("save_checkpoint", "resume_state", "pretrain_"),
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


_parsed = ByteCache(8 * 1024**2, 128)


def parse(path, data):
    ext = PurePosixPath(path).suffix.lower()
    if ext not in (".py", ".yaml", ".yml", ".json"):
        return {}
    # Store no raw source. Decoding gives callers independent nested values.
    key = (ext, sha(data))
    saved = _parsed.get(key)
    if saved is not None:
        return json.loads(saved)
    try:
        src = data.decode("utf-8-sig")
        if ext == ".py":
            result = python(src)
        else:
            import yaml

            try:
                result = config(src)
            except yaml.YAMLError as exc:
                return {"parse_error": type(exc).__name__}
    except (
        SyntaxError,
        ValueError,
        UnicodeError,
        RecursionError,
        TypeError,
        OverflowError,
    ) as exc:
        return {"parse_error": type(exc).__name__}
    _parsed.put(key, json.dumps(result, separators=(",", ":")).encode("ascii"))
    return result


def python(src):
    tree = ast.parse(src)
    symbols = []
    lines = src.splitlines()

    def visit(node, prefix, calls):
        for n in ast.iter_child_nodes(node):
            if (
                calls is not None
                and isinstance(n, ast.Call)
                and isinstance(n.func, (ast.Name, ast.Attribute))
            ):
                calls.add(ast.unparse(n.func)[:120])
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                symbols.append(
                    {
                        "kind": "import",
                        "name": ast.unparse(n)[:200],
                        "line": n.lineno,
                        "end": n.end_lineno,
                    }
                )
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = prefix + n.name
                cl = isinstance(n, ast.ClassDef)
                start = min([n.lineno] + [d.lineno for d in n.decorator_list])
                related = set()
                item = {
                    "kind": "class" if cl else "function",
                    "name": name,
                    "line": start,
                    "end": n.end_lineno,
                    "signature": lines[n.lineno - 1].strip()[:240],
                    "doc": (ast.get_docstring(n) or "")[:240],
                    "calls": [],
                    "digest": sha(ast.dump(n).encode()),
                }
                if cl:
                    item["bases"] = [ast.unparse(x) for x in n.bases]
                else:
                    item["arguments"] = ast.unparse(n.args)[:500]
                symbols.append(item)
                visit(n, name + ".", related)
                item["calls"] = sorted(related)[:32]
                if calls is not None:
                    calls.update(related)
            else:
                visit(n, prefix, calls)

    visit(tree, "", None)
    return {"symbols": symbols}


def config(src):
    import yaml

    tree = yaml.compose(src, Loader=yaml.SafeLoader)
    rows = []

    def visit(n, path, ancestors):
        if n is None:
            return
        if len(ancestors) > 40 or id(n) in ancestors or len(rows) > 10000:
            raise ValueError("Recursive or oversized YAML")
        parents = ancestors | {id(n)}
        if isinstance(n, yaml.MappingNode):
            for k, v in n.value:
                if not isinstance(k, yaml.ScalarNode) or SECRET.search(k.value):
                    continue
                visit(v, path + "." + k.value if path else k.value, parents)
        elif isinstance(n, yaml.SequenceNode):
            for i, v in enumerate(n.value):
                visit(v, f"{path}[{i}]", parents)
        elif isinstance(n, yaml.ScalarNode):
            rows.append(
                {
                    "key": path,
                    "value": n.value[:500],
                    "line": n.start_mark.line + 1,
                    "digest": sha((n.tag + n.value).encode()),
                }
            )

    visit(tree, "", set())
    return {"fields": rows}


def find(struct, query, kind):
    q = query.casefold()
    if kind == "config":
        for row in struct.get("fields", []):
            name = row["key"].casefold()
            if q in name or any(k in name for k in ALIASES.get(q, ())):
                yield {k: v for k, v in row.items() if k != "digest"}
    else:
        for row in struct.get("symbols", []):
            if q in row["name"].casefold() and (kind == "any" or row["kind"] == kind):
                yield {k: v for k, v in row.items() if k != "digest" and v}


def differences(a, b):
    result = []
    for field, label in [("fields", "key"), ("symbols", "name")]:

        def mapping(d, label=label, field=field):
            return {r[label]: r for r in d.get(field, ()) if "digest" in r}

        before, after = mapping(a), mapping(b)
        for k in sorted(before.keys() | after.keys()):
            x, y = before.get(k, {}), after.get(k, {})
            if x.get("digest") == y.get("digest"):
                continue
            action = "added" if not x else "deleted" if not y else "modified"
            row = {"change": action, "name": k, "kind": (x or y).get("kind", "config")}
            if field == "fields":
                row.update(before=x.get("value"), after=y.get("value"))
            result.append(row)
    return result


def compare(a, b, left, right, *, parsed=None):
    x, y = parsed if parsed is not None else (parse(left, a), parse(right, b))
    diff = "".join(
        difflib.unified_diff(
            a.decode("utf-8-sig").splitlines(True),
            b.decode("utf-8-sig").splitlines(True),
            fromfile=left,
            tofile=right,
        )
    )
    errors = [k["parse_error"] for k in (x, y) if "parse_error" in k]
    return {
        "identical": a == b,
        "left_hash": sha(a),
        "right_hash": sha(b),
        "diff": diff,
        "changes": [] if errors else differences(x, y),
        "parse_errors": errors,
    }


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
