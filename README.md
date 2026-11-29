<!-- Draft for the repository root. -->

# Cross Memory One Brain (CM1B)

Connect your AI agents to one Obsidian vault. Save a decision with Hermes, find it later in Codex, and edit the same Markdown note in Obsidian. CM1B exposes note search, reading, and writing through a local [Model Context Protocol (MCP) server](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports).

## How it works

```mermaid
flowchart LR
    O[Obsidian] <--> V[Markdown vault]
    A[Hermes, Codex, Antigravity, Claude Code] <-->|MCP over stdio| S[CM1B server]
    S <--> V
```

Each connected client starts CM1B as a local subprocess and passes it the vault path. You can open the vault in Obsidian at any time. Text search includes aliases and Unicode. The Hermes integration also offers optional scheduled maintenance and backups.

## Quick start from source

Install Python 3.10 or later, uv, and an MCP client that can launch a local stdio server. Open a terminal in the directory containing `setup.py` and `uv.lock`. Keep this directory in a stable location and keep the vault, profiles, and backups in separate directories. [Install uv](https://docs.astral.sh/uv/getting-started/installation/) · [Download Obsidian](https://obsidian.md/download)

The source package targets Windows, Linux, and Apple Silicon macOS. Its CI matrix includes Python 3.10 and 3.14. Intel macOS needs a separate dependency and runtime check because the locked dependency stack lacks an Intel macOS wheel for `cryptography`. For WSL, run the client and Python in the same environment. [Platform support](PORTABILITY.md)

Start with the preview for your shell. Check that dependency sync succeeds and that the preview points to the intended vault, then run the apply and verify commands.

### Windows PowerShell

```powershell
$vaultPath = Join-Path $HOME 'CM1B Example Vault'
uv sync --locked
uv run --no-sync python -B setup.py --vault "$vaultPath" --vault-only --dry-run
```

```powershell
uv run --no-sync python -B setup.py --vault "$vaultPath" --vault-only --apply
uv run --no-sync python -B verify.py --vault "$vaultPath" --vault-only
uv run --no-sync python -B setup.py --vault "$vaultPath" --print-mcp-config
```

### Linux and macOS

```bash
vault_path="$HOME/CM1B Example Vault"
uv sync --locked
uv run --no-sync python -B setup.py --vault "$vault_path" --vault-only --dry-run
```

```bash
uv run --no-sync python -B setup.py --vault "$vault_path" --vault-only --apply
uv run --no-sync python -B verify.py --vault "$vault_path" --vault-only
uv run --no-sync python -B setup.py --vault "$vault_path" --print-mcp-config
```

To use an existing vault, set the shell variable to its path before running the commands. The vault-only setup creates any missing `Inbox/`, `wiki/`, `boards/`, and `Logs/` directories. In Obsidian, choose **Open folder as vault**. The verifier checks those directories and runs a separate note read and write test in a temporary vault.

## Connect a client

The last quick-start command prints an `obsidian` entry with an absolute Python executable and an `args` array. Replace `PYTHON_PATH` with the value of `command`, `SERVER_PATH` with the path to `server.py`, and `VAULT_PATH` with the vault path. Use literal paths in the terminal and preserve the generated escaping when editing JSON. The examples use `cm1b` as the server name for separately configured clients. Choose another name if `cm1b` is already in use, and use that name throughout.

### Codex CLI

```text
codex mcp add cm1b -- "PYTHON_PATH" -B "SERVER_PATH" --vault "VAULT_PATH"
codex mcp get cm1b
```

Open a new session and check `/mcp`. The command writes a user-level entry. For a trusted project's own entry, use `[mcp_servers.cm1b]` in its `.codex/config.toml` with the same executable and argument array. Keep machine-specific paths private. [Codex MCP setup](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)

### Google Antigravity CLI and IDE

Merge the generated entry into the `mcpServers` object in `.agents/mcp_config.json` at the workspace root. Rename the entry to `cm1b` and keep its generated `command` and `args`. Preserve other entries and settings. The documented global config is `~/.gemini/config/mcp_config.json`.

In the CLI, open `/mcp` and reload the configuration. In the IDE, open **MCP Servers → Manage MCP Servers** to find the config and check the connection. [Antigravity MCP setup](https://antigravity.google/docs/mcp?tab=cli)

### Claude Code

Run these commands in the project where you want to use the vault.

```text
claude mcp add --scope local --transport stdio cm1b -- "PYTHON_PATH" -B "SERVER_PATH" --vault "VAULT_PATH"
claude mcp get cm1b
```

Use `--scope user` to share the connection across your projects on this machine. Check `/mcp` from the intended project and follow any client prompts. [Claude Code MCP setup](https://code.claude.com/docs/en/mcp)

### Hermes

Initialize a Hermes profile. Close its sessions and gateway before applying the setup. Replace `PROFILE_PATH` with the profile directory containing `config.yaml` and `VAULT_PATH` with the selected vault path. If you omit `--hermes-home`, the installer uses `HERMES_HOME` or the platform default, `%LOCALAPPDATA%\hermes` on Windows and `~/.hermes` on Linux and macOS. [Hermes installation and paths](https://hermes-agent.nousresearch.com/docs/getting-started/installation)

```text
uv run --no-sync python -B setup.py --vault "VAULT_PATH" --hermes-home "PROFILE_PATH" --dry-run
uv run --no-sync python -B setup.py --vault "VAULT_PATH" --hermes-home "PROFILE_PATH" --apply
```

Setup installs the integration files, adds the `obsidian` server to `config.yaml`, and adds a managed block to `SOUL.md`. It backs up changed profile files. Add `--skip-soul` to both commands to skip installing the block. Add `--with-cron` to both commands if you want Hermes to schedule maintenance and backups. Open a new session after applying. [Hermes MCP](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp) · [Hermes scheduled tasks](https://hermes-agent.nousresearch.com/docs/user-guide/features/cron)

To check that memory is shared, ask one client to save a test note to `Inbox/cm1b-test.md`. Ask another connected client to find it by title and read it back. Both clients must point to the same vault.

## Disable or uninstall

| Client | Disable | Remove the connection |
| --- | --- | --- |
| Codex CLI | Set `enabled = false` in the active `[mcp_servers.cm1b]` table, then start a new session. | For a CLI-added user entry, run `codex mcp remove cm1b`. For a manual entry, remove its table in the same scope. |
| Antigravity | Set `"disabled": true` on the `cm1b` entry and reload MCP. | Remove that entry from the config you edited and reload. |
| Claude Code | Toggle the server off in `/mcp` for the current project. | From the project, run `claude mcp remove cm1b --scope local`, or use `--scope user` for a user entry. |
| Hermes | Set `enabled: false` under `mcp_servers.obsidian` and reload MCP or restart the profile session and gateway. Pause the CM1B jobs by ID if you enabled scheduling. | Remove the CM1B server entry and the installed block between the `OBSIDIAN-BRAIN` markers in `SOUL.md`, if present. Remove the CM1B jobs by ID if you enabled scheduling. |

For a full Hermes uninstall, close the selected profile's sessions and gateway. Find the integration files under `skills/obsidian-brain/` and `scripts/` using the installer’s `payload_mapping` as a reference. Compare the profile's timestamped backups and remove only files created for this integration. Retain any backup settings needed to locate your archives. [Installer file mapping](setup.py) · [Upgrade and rollback guide](UPGRADING.md)

After disconnecting clients and stopping any scheduled jobs, close their sessions. Remove the source directory and its `.venv` when no client or job needs them. Keep the vault and backups.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| `FastMCP` import error or missing Python modules | Run `uv sync --locked` from the source directory again. Regenerate the config so the client uses that environment's Python. CM1B currently expects MCP 1.x. |
| Server fails to start | Confirm the absolute Python and script paths still exist. Regenerate the configuration if you moved the source or its environment. Review the client's MCP logs and restart or reload the client. |
| Tools absent or disabled | Confirm the config scope, selected profile, and project trust state. Start a fresh session when the client reads config at startup. |
| Agents see different notes | Compare the resolved vault path in each connection. Confirm the client and the server use the same operating-system environment, especially with WSL or a remote workspace. |
| No semantic results | Text search is available immediately. Semantic search needs a compatible existing index and a reachable embedding endpoint. Set `OBSIDIAN_SEARCH_SEMANTIC=0` in the server's environment for text-only search. |
| Write or lock error | Check permissions on the vault and lock location. Retry on a local filesystem with support for locking, atomic replacement, and hard links. [Platform support](PORTABILITY.md) |

## Data and backups

- A connected client can read and write Markdown in the selected vault. Connect clients you trust, and keep credentials outside the vault and source tree. Keep machine-specific MCP settings out of shared commits.
- MCP transport is local stdio. A cloud-backed client can send note content or maintenance context to its model provider. A configured external embedding endpoint can receive search queries when semantic search is active.
- Create a local backup with `uv run --no-sync python -B payload/scripts/vault_backup.py --vault "VAULT_PATH"`. Repeat with `--verify` to check the latest archive. The default destination is a vault-specific folder under `Backups/auto/` alongside the vault. Store these unencrypted ZIPs in a private location.
- Drive backup is optional. Install its dependencies with `uv sync --locked --extra drive`. Use `uv run --no-sync python -B payload/scripts/vault_drive_backup.py --vault "VAULT_PATH" --dry-run` to review the archive before supplying a private Drive folder and an authorized-user OAuth file.

## Installation references

CM1B starts with a locked source install, a preview, and an explicit client connection. Basic Memory illustrates launching a local MCP server with a Python tool runner. Hermes illustrates platform-specific installers, and Mem0 documents a separate path for a containerized service. [Basic Memory local install](https://docs.basicmemory.com/local/local-install) · [Hermes installation](https://hermes-agent.nousresearch.com/docs/getting-started/installation) · [Mem0 self-hosted setup](https://docs.mem0.ai/open-source/setup)

## License and credits

CM1B adapts the MCP server and vault engine from Eugeniu Ghelbur's Obsidian Second Brain. Avenox's setup guide informed the example vault and cross-client read-back check. [MIT license](LICENSE) · [Obsidian Second Brain](https://github.com/eugeniughelbur/obsidian-second-brain) · [Avenox setup guide](https://github.com/avenoxai/avenoxbeyin)
