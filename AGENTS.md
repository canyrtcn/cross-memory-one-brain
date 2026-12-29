# Install CM1B for a user

Follow this guide when the user asks you to install CM1B. Use the terminal on the machine that runs the selected MCP client so it can launch Python and access the vault. If the repository is private, use an authorized checkout or clone the link the user shared with existing GitHub credentials. If access is missing, ask for an authorized checkout.

## Prepare the install

1. Use the client the user names or the current client if it supports local stdio MCP. If you cannot identify a compatible client, ask which one to connect.
2. Use the vault path the user provides. For a new vault, choose an unused directory such as `../CM1B Example Vault`. For an existing vault, select the root folder containing `.obsidian`. Keep the vault, source checkout, CM1B state and any Hermes profile in separate directories. Keep the checkout in a stable location because the client settings contain absolute paths.
3. Run the setup commands from the root of the checkout or extracted release, where `setup.py` and `uv.lock` are located. Use uv and 64-bit Python 3.10 or later. On Intel macOS, build the locked dependencies in the project environment before running setup. [Install uv](https://docs.astral.sh/uv/getting-started/installation/) · [Intel macOS source installation](docs/platform-support.md#intel-macos-source-installation)

## Update an existing installation

For the desktop app, see [connection buttons and consent](docs/upgrading.md#connection-steps) · [Bağlantılar ve onaylar](docs/upgrading.md#masaüstü-bağlantıları). Ask before enabling chat capture or restarting Hermes. A shared gateway needs separate approval for all affected profiles. **Update all** never grants restart permission. Use the on-screen action names. **Keep running** retains the saved connection and skips the shared restart.

Sohbet kaydını açmadan veya Hermes’i yeniden başlatmadan önce kullanıcıya sorun. Paylaşılan ağ geçidi için ayrıca onay alın. **Tümünü güncelle** yeniden başlatma izni vermez. Ekrandaki düğme adlarını kullanın. **Açık bırak** kaydedilen bağlantıyı korur ve ortak hizmeti yeniden başlatmaz.

The following steps cover command-line upgrades.

Identify the current vault and client configuration scope. Back up the vault and the selected client settings or Hermes profile, keep the previous package, and close the clients and Hermes gateway that use the vault before applying changes.

For an existing Hermes profile, use the two Hermes commands below with `--upgrade` and the original installation options on both invocations. Review the preview for the same vault and profile. For an existing stdio registration, run the stdio preview and apply commands below using the same vault. Update the recognized entry in place using the new Python executable and server path, while preserving its existing name, vault arguments, environment, and other settings. Keep a disabled connection disabled.

Verify the updated clients before resuming shared writes. See the [upgrade and rollback guide](docs/upgrading.md).

## Install for Codex, Claude Code, Antigravity, or another stdio client

Replace `VAULT_PATH` with the selected path. Run the preview first. If it resolves to the intended vault, run the apply command. It installs the locked dependencies, prepares the vault directories, verifies the server, and prints the client settings.

```text
uv run --locked python -B setup.py --quick-start --vault "VAULT_PATH" --dry-run
uv run --locked python -B setup.py --quick-start --vault "VAULT_PATH" --apply
```

After `Installation verified.`, use `CM1B` for a new Codex entry and `cm1b` for other new stdio registrations. Use the exact executable and argument list from the output. To get JSON without the install summary, run `uv run --locked python -B setup.py --vault "VAULT_PATH" --print-mcp-config`.

- [Codex CLI](README.md#codex-cli)
- [Claude Code](README.md#claude-code)
- [Google Antigravity CLI and IDE](README.md#google-antigravity-cli-and-ide)
- [Other stdio MCP clients](README.md#other-stdio-mcp-clients)

Merge the entry into the intended project, workspace, or user configuration. Reuse an existing CM1B entry if it already points to the chosen vault. If an entry with the same name belongs to another setup, use a distinct name for the new connection or ask the user which entry to update.

## Install for Hermes

Use the selected Hermes profile directory containing `config.yaml`. If the user asks to connect their current profile, use its resolved `HERMES_HOME` or [platform default](docs/platform-support.md). Ask which profile to connect if the target is ambiguous. If `mcp_servers.obsidian` already points to a different vault, confirm the intended vault before changing it.

Replace `VAULT_PATH` and `PROFILE_PATH`, then check both resolved paths in the preview. Apply while the selected profile's sessions and gateway are stopped.

```text
uv run --locked python -B setup.py --quick-start --vault "VAULT_PATH" --hermes-home "PROFILE_PATH" --skip-soul --dry-run
uv run --locked python -B setup.py --quick-start --vault "VAULT_PATH" --hermes-home "PROFILE_PATH" --skip-soul --apply
```

For a separate check of this installation, keep the same prompt setting.

~~~text
uv run --locked python -B verify.py --vault "VAULT_PATH" --hermes "PROFILE_PATH" --skip-soul
~~~

Omit `--skip-soul` from the check when setup installed the managed prompt.

The installer registers the MCP server as `obsidian` and verifies the selected profile. To install the managed `SOUL.md` block, omit `--skip-soul` from both commands. For optional maintenance jobs, see the [Hermes setup instructions](README.md#hermes). Follow the [upgrade guide](docs/upgrading.md) when updating an existing managed installation.

If the user asks for direct tool loading, add `--hermes-direct-tools` to both commands. This gives the model the full schemas for search, read, and save without a skill on Hermes builds that support `tools.tool_search.keep`. Use `--hermes-direct-tools=all` for profile-wide direct loading when requested. [Direct tool loading](README.md#direct-tool-loading)

## Local backup, Google Drive backup, and archive maintenance schedules

Keep the three schedules separate (`--frequency` accepts `daily`, `twice_daily`, `weekly`, `monthly`; add `--weekday Mon..Sun` for weekly or `--day 1..28` for monthly):

- **Local vault backup:**
  ```text
  uv run --locked python -B -m cm1b_install.maintenance --vault "VAULT_PATH" --dry-run set 23:30 --frequency daily
  uv run --locked python -B -m cm1b_install.maintenance --vault "VAULT_PATH" set 23:30 --frequency daily
  uv run --locked python -B -m cm1b_install.maintenance --vault "VAULT_PATH" status
  ```
- **Google Drive cloud backup** (requires `uv sync --locked --extra drive` + user's private Drive folder ID and OAuth token JSON):
  ```text
  uv run --locked python -B -m cm1b_install.drive_maintenance --vault "VAULT_PATH" config --folder-id "DRIVE_FOLDER_ID" --token-file "TOKEN_JSON" --keep 7
  uv run --locked python -B -m cm1b_install.drive_maintenance --vault "VAULT_PATH" --dry-run run-now
  uv run --locked python -B -m cm1b_install.drive_maintenance --vault "VAULT_PATH" set 23:45 --frequency weekly --weekday Sun
  uv run --locked python -B -m cm1b_install.drive_maintenance --vault "VAULT_PATH" status
  ```
- **Conversation archive maintenance** (works for `hermes`, `codex`, `claude-code`, `antigravity`, `opencode`, `openclaw`, or `all`):
  ```text
  uv run --locked python -B -m cm1b_install.archive_schedule --vault "VAULT_PATH" set 22:30 --frequency daily
  uv run --locked python -B -m cm1b_install.archive_schedule --vault "VAULT_PATH" status
  uv run --locked python -B -m cm1b_install.archive_maintenance --vault "VAULT_PATH" --source-client hermes --dry-run
  ```

Follow the [maintenance guide](docs/maintenance.md) for host scheduler requirements and supported providers.

## Confirm the connection

Reload MCP or open a fresh session in the configured client and check for tools such as `obsidian_search` and `obsidian_read_note`. The installer checks MCP in a temporary vault. Use an example vault for the [cross-client note test](README.md#verify-the-handoff).

Report the client and configuration scope, the resolved vault path, and the verification result. If you cannot access the client or its host, report which step is pending and share the generated settings if they were produced on that host.

## OpenCode, DeepSeek Harness, and OpenClaw

Use the desktop Integrations page or follow the native [profile instructions](docs/platform-support.md#opencode-deepseek-harness-and-openclaw). Check the client's actual tool list after restarting it. Ask before enabling live capture; when enabled via Integrations, CM1B also adds and maintains a marker-bounded English live-capture rule in the client's local instruction file (`AGENTS.md`, `CLAUDE.md`, `SOUL.md`, or `GEMINI.md` — see [live capture rules](docs/live-capture.md)). If the user requests project guidance, bind that repository, preview the project memory guide and preserve existing instructions. Never import a checkout or copy chat history into a vault by default.
