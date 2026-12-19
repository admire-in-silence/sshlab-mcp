# Security policy

## Supported versions

Security fixes are applied to the latest version on the `main` branch.

## Reporting a vulnerability

Please do not report security vulnerabilities in public GitHub issues, discussions, or pull requests.

Use GitHub private vulnerability reporting for this repository:

<https://github.com/admire-in-silence/sshlab-mcp/security/advisories/new>

Include the affected version or commit, a description of the impact, reproduction steps, and any relevant logs or configuration with secrets removed. Never include real SSH passwords, private keys, access tokens, or other credentials; revoke any credential that may have been exposed.

If private vulnerability reporting is unavailable, contact the repository owner privately through GitHub before disclosing details publicly.

## Scope and known boundaries

- sshlab-mcp runs a local stdio MCP server and connects to remote Linux hosts over SSH. It does not expose an unauthenticated network service.
- SSH passwords are stored in the current Windows user's Credential Manager; project and server configuration files never contain passwords.
- Call logs are local-only and use best-effort redaction. They may still contain code, configuration excerpts, or training logs; keep them local and use `SSHLAB_MCP_CALL_LOG=off` when recording is not wanted.
- Remote training runs with the permissions of the configured SSH account and is not sandboxed by sshlab-mcp.
- Multiple MCP clients and agents connected under the same Windows user share the same credentials, project permissions, and local state.
- The DeepSeek Harness plugin package (`dsh/sshlab-mcp`) bundles the sshlab-mcp Python source and a pinned requirements list, but no Python dependencies or virtual environment. It declares no npm install/build scripts; after installation, its Host half automatically prepares a per-user virtual environment under `~/.sshlab-mcp/runtime/<version>/` by using DSH's bundled primary-runtime Python only on Desktop or when `DSH_PRIMARY_RUNTIME` is explicitly set (and the system Python 3.11+ otherwise), then running `pip install` into that separate environment after probing the official PyPI index and domestic mirrors for the fastest reachable source (network access is needed the first time). It also registers an authenticated local route under `/sshlab-mcp/api`; the Web page sends configuration changes and an optional SSH password only to that route. The password is forwarded to the local sshlab-mcp Python bridge over stdin and stored only in Windows Credential Manager. When the DSH sidebar terminal controller is available, the Host plugin observes `session/event` records and, on the first `mcp__sshlab_mcp__*` PTC dispatch per session, can open one sidebar terminal that runs the local sshlab-mcp `calls --follow` viewer (no network access); served session IDs are recorded in `~/.sshlab-mcp/log-terminal-sessions.json` so closing the terminal or restarting DSH does not reopen it for the same session; DSH standard-mode direct tool calls never open it; this feature is off by default and can be enabled with `mcpLogTerminal: true`; logs may contain sensitive argument/result summaries. Review the package and its requirements before installing it.

Please report vulnerabilities in third-party dependencies to the corresponding upstream projects as well.
