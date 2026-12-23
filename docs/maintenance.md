# Daily maintenance

## Verified local backups

Choose a daily local time for a vault. The job takes a local backup, checks its file manifest and SHA-256 digests, and records a short result. It uses the same vault lock as CM1B writes and keeps the last good backup if a new archive is incomplete or suspicious. It works independently of the connected client and leaves the live notes as they are. The backup contains vault files and excludes the Hermes conversation cursor and draft state.

- **Desktop app.** Choose the target vault and open **Settings → System**, or use **Daily backup…** from the vault bar. Check the vault name, ZIP folder, and last backup before setting a local time such as `19:30`. Choose **Schedule daily backup** or **Save backup time**. **Turn off schedule** stops future runs and keeps the existing ZIP files. **Refresh backup status** reads the schedule and last result.
- **Manual install.** Add `--daily-backup 19:30` to the usual `setup.py` preview and apply commands. Set a time only for a vault you have selected.
- **Agent-assisted install.** Give the agent the vault and local time to use. The instructions in [AGENTS.md](../AGENTS.md) use the same preview and apply steps.

To manage the schedule after setup, run from the installed checkout or extracted package.

```sh
uv run --locked python -B -m cm1b_install.maintenance --vault "VAULT_PATH" --dry-run set 19:30
uv run --locked python -B -m cm1b_install.maintenance --vault "VAULT_PATH" set 19:30
uv run --locked python -B -m cm1b_install.maintenance --vault "VAULT_PATH" status
uv run --locked python -B -m cm1b_install.maintenance --vault "VAULT_PATH" remove
```

`status` displays registration and the last verified run receipt. The local result reports the archive name, status, and exit code. Check the first run after setting up or moving an installation. The schedule points to the Python interpreter and CM1B checkout used to register it. Running `set` from the replacement installation updates the owned schedule. Removing the schedule keeps the verified backups. The backup worker stores archives in the current user's CM1B application data directory, below `maintenance/<vault-job>/archives`.

| Host | Scheduler | Requirements |
| --- | --- | --- |
| Windows | Task Scheduler | Current user with an interactive session and a PowerShell policy that permits the bundled script. The scheduler can catch up missed starts when it can run the task. |
| Linux | systemd user timer | A running systemd user manager. A persistent timer catches up when the user manager restarts. |
| macOS | launchd LaunchAgent | Current user with a graphical login and filesystem access to the chosen vault. Vaults in protected folders may need macOS permission for the saved interpreter. |

The host applies its own daylight saving and missed-start rules. The job uses the same vault lock as normal CM1B operations. Schedule backups once per vault when possible. A Hermes local backup and an OS backup have separate retention stores and can both create archives if both are enabled.

## Hermes conversation archive

Hermes has an additional opt-in agent job that reviews its own conversation archive and can update the vault. It appends verified, durable information to an unambiguous note. If one clearly grounded item belongs to a new topic, it can create a named note below `Inbox/automatic-notes/` after checking for duplicates. Eligible items that still need a decision appear in [Pending Notes](pending-notes.md). It needs a compatible Hermes CLI, a running scheduler, and an active model configuration. The job uses the model selected in Hermes when it runs.

### Choose the archive model

In the desktop application, open **Settings → Maintenance model** for the selected vault. Choose any detected local command-line client — **Antigravity CLI (`agy`)**, **Codex CLI**, **OpenCode CLI**, or **Ollama** — or configure **OpenCode Go API** or an **OpenAI-compatible API**, then select a model, reasoning effort, and **Maintenance report profile** (`Default profile` or any named profile under `profiles/`, such as `brain`). Use **Refresh model list** after adding or removing models. Every scheduled run automatically scans **all** Hermes profiles (`default` plus every named profile under `profiles/` with a `state.db`) and delivers the maintenance summary report to the chosen report profile's Hermes Bot Chat. This controls the portable conversation archive worker (`cm1b_install.archive_maintenance`), which runs automatically right after the verified daily local backup.

The archive worker applies three built-in safety and quality gates without fragile host/config byte seals: deterministic secret and credential redaction before analysis or storage, explicit Turkish/English user opt-out handling (`SOURCE_OPTED_OUT`), and practical schema, verbatim-echo, and source-grounding validation. All vault writes use standard `expected_rev` concurrency checks, duplicate detection, and **Pending Notes** staging for ambiguous or duplicate-blocked items.

An existing native Hermes cron archive job continues to work with providers configured in the selected Hermes profile, and selecting a CM1B-managed provider such as Antigravity CLI switches the vault to the portable archive model automatically. [Hermes and OpenCode](https://opencode.ai/docs/console/harnesses/hermes/)

- For **OpenCode Go**, set `OPENCODE_API_KEY` in the account environment available to the scheduled process, or enter the name of another environment variable containing the key. CM1B sends OpenCode's required `x-opencode-session` header. [OpenCode Go catalog](https://opencode.ai/docs/console/api/models/) · [OpenCode session header](https://opencode.ai/docs/console/harnesses/#sessions)
- For an **OpenAI-compatible API**, enter its base URL and the name of an environment variable containing its key, if needed. The provider must expose `/models` and `/chat/completions`. HTTPS and local loopback HTTP are supported. Refresh to see model IDs. The saved setting holds the variable name. The API key stays in the environment.

For a new Hermes schedule, combine `--with-cron` with `--hermes-maintenance-time 22:30`. Use the optional inference settings in CM1B 1.27.1 to pin the archive job to a configured provider and model. Replace the placeholders with identifiers available in the selected Hermes profile:

```sh
uv run --locked python -B setup.py --vault "VAULT_PATH" --hermes-home "PROFILE_PATH" --with-cron --hermes-maintenance-time 22:30 --hermes-maintenance-provider "PROVIDER" --hermes-maintenance-model "MODEL_ID" --hermes-maintenance-effort high --dry-run
uv run --locked python -B setup.py --vault "VAULT_PATH" --hermes-home "PROFILE_PATH" --with-cron --hermes-maintenance-time 22:30 --hermes-maintenance-provider "PROVIDER" --hermes-maintenance-model "MODEL_ID" --hermes-maintenance-effort high --apply
```

The preview lists the selected settings. The installer checks that the Hermes CLI supports every requested option and verifies their saved values after registration. The conversation archive job receives these options. The vault backup runs without a language model. Use a provider already configured in Hermes; these options do not require API keys. Omit any inference option to use Hermes's configuration. An unpinned job follows its Hermes cron default, then the main agent model. Supported reasoning levels depend on the chosen provider.

**Existing installations.** Setup and upgrades keep the existing job's schedule and inference settings. In the Hermes dashboard, edit **Obsidian daily maintenance** and select its model and reasoning effort. You can also use the native CLI in the same Hermes profile. If you installed with a non-default profile path, set `HERMES_HOME` in that shell to the path used at installation (PowerShell: `$env:HERMES_HOME = "PROFILE_PATH"`; Bash: `export HERMES_HOME="PROFILE_PATH"`).

Then run:

```sh
hermes cron list
hermes cron edit JOB_ID --provider "PROVIDER" --model "MODEL_ID" --reasoning-effort high
hermes cron list
```

Use the archive job's ID from the list. The Hermes dashboard shows the saved model, provider and reasoning effort. A CM1B setup preview with `--with-cron` also displays these settings for an existing job. To follow Hermes defaults again on a compatible CLI, use `hermes cron edit JOB_ID --unpin --reasoning-effort=`. Refer to the [Hermes scheduled tasks guide](https://hermesagent.com/docs/user-guide/features/cron) for provider, model and reasoning option availability. After any model change, check the next run in Hermes. The same Hermes archive job can be used when the vault is connected through the CM1B desktop application.

Codex, Claude Code and Antigravity can use the local daily backup schedule and opt-in [in-turn live capture](live-capture.md). Their historical conversation archives have their own storage and lifecycle. The portable backup schedule leaves them untouched.

## Vault access

Set `OBSIDIAN_READ_ONLY=1` in a server connection's environment to expose only the seven read-only MCP tools. Remove the flag and reload the connection to restore ordinary capabilities. Keep personal vaults and team vaults on separate connections when they need different access. The [project folder search filter](project-memory.md) narrows retrieval results within a connection.


Review deferred drafts and verify their local backup from [Pending Notes](pending-notes.md). The daily local backup receipt records draft snapshot errors separately from the vault archive.
