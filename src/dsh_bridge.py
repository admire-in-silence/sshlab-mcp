"""JSON-over-stdin admin bridge for the DSH configuration page."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import configuration
import profiles
import projects


def dispatch(action, request):
    if action == "status":
        return configuration.overview()
    if action == "server_add":
        return configuration.add_server(
            request.get("alias", ""),
            request.get("host", ""),
            request.get("username", ""),
            request.get("port", 22),
            request.get("name", ""),
            request.get("permissions"),
            request.get("password"),
        )
    if action == "server_update":
        return configuration.update_server(
            request.get("alias", ""),
            request.get("host"),
            request.get("port"),
            request.get("username"),
            request.get("name"),
            request.get("permissions"),
            request.get("password"),
        )
    if action == "server_password":
        return configuration.set_password(
            request.get("alias", ""), request.get("password", "")
        )
    if action == "server_test":
        return configuration.test_server(request.get("alias", ""))
    if action == "server_switch":
        return configuration.test_server(request.get("alias", ""), switch=True)
    if action == "project_add":
        return configuration.add_project(
            request.get("new_project_id", ""),
            configuration.project_directory(
                request.get("local_root", ""), require_absolute=True
            ).as_posix(),
            request.get("remote_root", ""),
            request.get("python", ""),
            request.get("servers", []),
            request.get("name", ""),
            request.get("primary", "src"),
            request.get("local_code", "."),
            request.get("remote_code", "src"),
            request.get("datasets", ""),
            request.get("permissions"),
        )
    raise ValueError("未知操作。")


def main():
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf8"))
        if not isinstance(request, dict):
            raise TypeError("请求格式无效。")
        action = request.get("action", "")
        result = dispatch(action, request)
        if not isinstance(result, dict):
            result = {"result": result}
        result.setdefault("ok", True)
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        projects.ProjectError,
        profiles.ProfileError,
        RuntimeError,
    ) as exc:
        result = {"ok": False, "error": str(exc)}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf8"))


if __name__ == "__main__":
    main()
