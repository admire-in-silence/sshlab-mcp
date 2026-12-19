"""Global stdio service and isolated background worker entry point."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def main():
    import projects

    # projects.START records the caller first. Keep FastMCP's .env search out
    # of arbitrary repositories, including worktrees that are not registered.
    os.chdir(Path(__file__).resolve().parent)
    import background

    if len(sys.argv) > 1:
        kind, project_id, revision, alias, scope = sys.argv[1:]
        project = projects.require(projects.choose(projects.catalog(), project_id))
        if revision != project.version:
            raise projects.ProjectError("Project changed before worker startup")
        with projects.bind(project):
            background.main(kind, alias, scope)
        return
    from server import mcp

    try:
        project = projects.choose(projects.catalog())
        if project:
            with projects.bind(project.check()):
                background.recover_once(project)
    except (projects.ProjectError, OSError):
        pass  # Keep discovery available for diagnostics if a project is offline.
    try:
        import calllog

        calllog.maintain()
    except Exception:  # noqa: BLE001 -- optional logging cannot prevent MCP startup
        print("Call log maintenance unavailable.", file=sys.stderr)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
