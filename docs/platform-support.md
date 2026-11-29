# Platform support

## Runtime

| Area | Windows | Linux | macOS (Apple Silicon) |
| --- | --- | --- | --- |
| Core vault, MCP and backup | Python 3.10+ | Python 3.10+ | Python 3.10+ |
| Default Hermes profile | `%LOCALAPPDATA%/hermes` | `~/.hermes` | `~/.hermes` |
| Cross-process locks | `msvcrt` byte lock | `fcntl.flock` | `fcntl.flock` |
| Optional scheduler | Hermes CLI and local scheduler | Hermes CLI and local scheduler | Hermes CLI and local scheduler |
| Optional Drive backup | Locked `drive` extra | Locked `drive` extra | Locked `drive` extra |

The project uses native `pathlib` paths for local filesystem and process calls. MCP note paths and ZIP entries use forward slashes. The installer writes an executable and argument array for MCP stdio. Keep the interpreter and scripts reachable from the client host. When using WSL, run Python and the MCP client in the same OS environment or configure an explicit bridge.

The locked MCP dependency chain includes `cryptography`. Its current macOS wheels target Apple Silicon. A locked, binary-only install on Intel macOS fails during dependency resolution. Intel macOS still needs a supported dependency stack and a native runtime test. [Cryptography platform changes](https://cryptography.io/en/50.0.2/changelog/#v49-0-0)

The profile and file-lock adapters live in `payload/scripts/osb_platform.py`. An installed MCP server and backup script share a per-user lock path derived from the resolved vault path. Use the same account and filesystem path for concurrent local writers. The lock location must be writable. Cooperating operations time out when they cannot acquire a lock. Obsidian and other editors can still edit files independently.

Use a local filesystem with advisory locks, atomic replace and hard links. New-note creation uses a same-filesystem hard link. Shared volumes, some removable media, synchronized vaults and case-sensitive or Unicode-normalizing volumes need separate validation. Keep vault-relative names unique across case and normalization rules when moving between platforms. The local backup format preserves file bytes. Restore permissions and ACLs separately as required.

Optional post-write hooks can use the MCP server environment variable `OBSIDIAN_POST_WRITE_ARGV` containing a JSON array of strings. Give it a native executable and any static arguments. For scripts, supply the interpreter followed by the script path. The tool appends the vault path, note path and action. The existing `OBSIDIAN_POST_WRITE_CMD` string is still accepted when no JSON argv is set. Use `OBSIDIAN_POST_WRITE_TIMEOUT` for the direct child's timeout in seconds. A hook that starts background children is responsible for their lifetime.

## Scheduling

The core integration and manual backups require only Python and the MCP client. Hermes scheduling is optional. The installer registers jobs through the Hermes CLI. The maintenance prompt contains an argv vector and launcher prefixes for Bash and PowerShell on the local host. The backup job uses Hermes' Python script runner and standard-library dependencies. Managed cron profiles need the chosen interpreter, a host-local terminal and access to the vault. [Hermes installation](https://hermes-agent.nousresearch.com/docs/getting-started/installation) ? [Hermes script-only cron](https://hermes-agent.nousresearch.com/docs/guides/cron-script-only)

## Automated coverage

The CI matrix covers Windows, Ubuntu and Apple Silicon macOS with Python 3.10 and 3.14. Each job tests the core environment before adding Drive dependencies and running the full suites and release verification. Tests cover a temporary Hermes configuration, real MCP stdio, local backup and verification, paths with Unicode and spaces, process lock contention, and scheduler registration and rollback with synthetic responses. [GitHub-hosted runner architectures](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)

Real Hermes scheduler execution with a model provider, client-specific GUI launches, network filesystems and authenticated Drive round-trips require integration environments. Use a temporary profile and vault for those checks.
