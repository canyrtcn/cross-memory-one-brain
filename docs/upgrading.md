# Upgrading and rolling back

## Upgrade the package

1. Back up the vault and Hermes profile. Close client sessions and the profile's gateway. Check the incoming source manifest.
2. Keep the previous package separately. Place the new package in a stable location and run `uv sync --locked` from its root. The current release manifest is `distribution/manifest.json`. Packages built before the layout change have `manifest.json` at the root. If the project moved, use `setup.py --print-mcp-config` to get updated paths for non-Hermes clients.
3. Preview and apply with the same vault and profile. Include the original installation flags, such as `--with-cron`, `--skip-soul`, or `--hermes-direct-tools`, on both invocations.

~~~text
uv run --no-sync python -B setup.py --vault "VAULT_PATH" --hermes-home "PROFILE_PATH" --upgrade
uv run --no-sync python -B setup.py --vault "VAULT_PATH" --hermes-home "PROFILE_PATH" --upgrade --apply
~~~

The installer backs up and refreshes its managed files and SOUL block. It can update the Python command for an MCP entry that points to the same installed server and vault. Other YAML settings and MCP environment variables are retained. The `--force` alias still works. Review the timestamped `.bak` copies when you have customized an installed file.

Update and restart every CM1B writer and backup runner for a shared vault before using it across different profiles. Older runners only participate through their original profile lock. Undo records stay in the profile that created them.

Compatible cron jobs retain their names, IDs, schedules, delivery settings and enabled states. Older maintenance prompts can still point to a previous Python environment. Keep that environment available or update the job with the new launcher before moving it. Preview reports unrecognized or conflicting cron jobs for review.

## Update with the desktop app

1. Open **Updates** and choose **Check now**. Enable **Automatically check for updates** to check GitHub for a stable release at startup and up to once a day while the app is open. The check sends a request to the public release API. Downloads and launches each require a click.
2. Choose **Download update** to check the downloaded bytes against the SHA-256 published by GitHub and prepare the release in its own local folder. CM1B selects a matching package for Windows x64, Linux x64 or macOS (Apple Silicon and Intel). If no compatible desktop package is available, it looks for the source ZIP. Only the source route requires uv and a Tk-enabled Python. For Intel Mac source builds, check the [prerequisites](platform-support.md#intel-macos-source-installation). Choose **Open updated app** when preparation succeeds. Keep the previous release for rollback.
3. Back up the vault and client settings. Close the client and, for Hermes, its gateway. If automatic connection updates are off or a connection still needs review, choose **Integrations**, select the client and its current vault, then choose **Update connection**. The desktop app preserves the existing vault, other client settings, and a connection's disabled state. For a managed Hermes connection, it reuses the installer to back up and verify updated files. A Hermes profile with a guarded archive uses its own verified upgrade first. Reopen each client and confirm that its enabled CM1B tools load.

### Automatic connection updates

In **Updates**, enable **Keep existing MCP connections up to date** once. This is optional and separate from checking for releases. CM1B checks recognized, enabled local connections at startup and on **Refresh apps**. The setting covers Hermes, Codex, both Claude clients, Antigravity, OpenCode, DeepSeek Harness and OpenClaw. It never enables chat capture or a disabled server.

- **Client or gateway open** — CM1B waits when it detects an active host. It checks again after one minute while running, or on the next start. Close background gateways too. A running process keeps the code it already loaded.
- **Closed** — CM1B checks the release manifest, tests the packaged server with a disposable vault, backs up changed files, updates the launcher and checks the saved route. For managed Hermes profiles it also updates recognized server files and their helpers in the skill. Private jobs, schedules, instructions, credentials and vault selection stay in place. Failed checks trigger rollback.
- **Review needed** — Keep the previous package until every client works. Use **Integrations → Review updates** for custom runtimes, changed paths outside an approved move, guarded profiles or unrecognized files. Check customizations before using the full Hermes installer. To use an older or different copy intentionally, turn off automatic connection updates and review its paths before re-enabling it.

Detection uses local process names and launcher arguments. Custom wrappers can hide the client. Close such clients before upgrading. You can turn the option off at any time to stop future checks. The connection updater never terminates a client.

**Does the connection follow my update?** A new Hermes connection made in Integrations runs the server directly from the package. If the executable and server paths stay the same, the next MCP process loads the updated files. Restart Hermes and its gateway to replace running processes. If you installed to a different folder, review the saved paths before removing the previous version.

**Why does Hermes sometimes need a second step?** A managed Hermes profile runs its own copy of the CM1B server. Replacing the desktop package can leave that copy unchanged even at the same installation path. CM1B checks the launcher and managed files on startup and when you refresh apps. The number next to **Integrations** counts connections that need review. Choose **Review updates** to select the saved connection and vault. This only opens the review. If automatic updates are off or the profile needs review, follow step 3 and restart Hermes and its gateway. No full reinstall is needed. A client already running an older server may also need a restart when no files need updating.

Use **Daily backup…** to confirm the existing time in the updated app if you use its built-in backup schedule. This registers the new launcher at the same time. Use the command-line upgrade steps when you need to review Hermes cron or direct-tool settings. Keep the previous package and the timestamped backups until your clients and backup schedule work with the new version.

### Opening a portable update from 1.32.0

Finish your work in the old window and quit CM1B. If closing the window hides it, use **Quit CM1B** from the tray. The new window waits for the old app to release your profile. Cancelling that wait leaves the old app running.

In **Updates**, choose **Review connections** if it appears. Review the saved vault, close the corresponding client and use **Update connection** in **Integrations**. Repeat for the other clients. Disabled connections stay disabled. Keep the old directory until your shortcuts, clients and scheduled jobs all use the new path. Reopen the previous app and use the same connection steps to roll back.

## Legacy archives and state

- New local backups use `Backups/auto/vault-<id>/`. Set `OBSIDIAN_BACKUP_DIR` to choose a different backup parent. Moving a vault to another location or operating system can change its identity and start a new archive series.
- On Linux and macOS, the first backup after upgrading restricts the current vault-specific directory to its owner. Review filesystem permissions on older copies stored outside that directory.
- Old shared local archives stay where they were created. When a legacy ZIP manifest includes the original vault path, use `vault_backup.py --vault "OLD_VAULT_PATH" --verify --zip "OLD_ARCHIVE_PATH"`. For archives whose original vault cannot be confirmed, inspect their sources separately and rehearse restoration into a temporary vault.
- Drive retention applies to uploads associated with the current vault identity. Keep older unscoped uploads as manual archives.
- If a Drive backup exits with code `3`, use the file ID in the error to check the unverified upload in Drive. This code means permanent deletion could not be confirmed.
- Maintenance watermarks, queue and operation journal keep their existing profile paths. The installed backup script includes them only for its configured vault. For a standalone backup, you can explicitly supply `OBSIDIAN_SESSION_STATE` for that vault.

## Recover an interrupted note undo

CM1B saves the affected files' starting contents before applying an undo. It retries file I/O while holding the vault write lock. If the undo fails, CM1B restores those starting contents and reports the failure.

If the response reports `reconcile_required`, resolve the filesystem problem and apply the same undo operation again. CM1B settles its saved recovery record before applying a new undo. Previewing the operation leaves the recovery record and vault files in place. Keep the existing undo history until the recovery completes.

## Roll back

In the desktop integration manager, use **Disable** to pause a connection. To return a connected app to its previous vault, select that folder as the target and use **Switch vault**. To restore client settings directly, compare the timestamped `.bak` copies beside the client config. Reopen the client to load the restored settings.

If verification fails during installation, the installer attempts to revert changes from that run and reports conflicts. To roll back a completed upgrade, use the previous source package and its locked environment. Compare the timestamped profile backups and restore the installer-managed files and relevant configuration fields. If the upgrade added a cron job, check its ID in Hermes before removing it. Rehearse archive restoration in a temporary vault before using the archive on the original vault.

To undo direct tool loading, compare the `config.yaml` backup from that run and restore the previous `tools.tool_search.keep` entries. For `--hermes-direct-tools=all`, restore the previous Tool Search mode. Start a fresh Hermes session to pick up the restored settings.
