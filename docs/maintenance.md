# Maintenance and backups

CM1B keeps three schedules separate so each job runs at the right cadence and time:

1. **Local vault backup (`cm1b-vault-*`)** — LLM-free verified ZIP snapshots of the vault.
2. **Google Drive cloud backup (`cm1b-drive-*`)** — optional verified uploads to your private Drive folder.
3. **Conversation archive maintenance (`cm1b-archive-*`)** — AI extraction of durable facts from your chosen client's session archive.

All three support **daily**, **twice daily** (`twice_daily`, 12 hours apart), **weekly** (`--weekday Mon..Sun`), and **monthly** (`--day 1..28`) cadences in local time.

## Verified local backups

Choose a local time and cadence for a vault. The job takes a local backup, checks its file manifest and SHA-256 digests, and records a short result. It uses the same vault lock as CM1B writes and keeps the last good backup if a new archive is incomplete or suspicious. It works independently of the connected client and archive maintenance, leaving live notes untouched.

- **Desktop app.** Choose the target vault and open **Settings → Local vault backup**, or use **Daily backup…** from the vault bar. Select the frequency (`Daily`, `Twice daily`, `Weekly`, `Monthly`) and local time (for example `23:30`). **Turn off schedule** stops future runs and keeps existing ZIP files.
- **Manual / terminal install.** Run from the installed checkout or extracted package:

```sh
uv run --locked python -B -m cm1b_install.maintenance --vault "VAULT_PATH" --dry-run set 23:30 --frequency daily
uv run --locked python -B -m cm1b_install.maintenance --vault "VAULT_PATH" set 23:30 --frequency daily
uv run --locked python -B -m cm1b_install.maintenance --vault "VAULT_PATH" set 23:30 --frequency weekly --weekday Sun
uv run --locked python -B -m cm1b_install.maintenance --vault "VAULT_PATH" status
uv run --locked python -B -m cm1b_install.maintenance --vault "VAULT_PATH" remove
```

## Google Drive backups

Upload verified vault ZIP snapshots to your own private Google Drive folder on an independent schedule (`daily`, `twice_daily`, `weekly`, or `monthly`) or on demand:

- **Desktop app.** Open **Settings → Google Drive backup**, enter the private Drive folder ID, choose your OAuth token JSON file, set retention (`Keep copies`) and cadence, then select **Schedule Drive backup** or **Back up to Drive now**.
- **Terminal / AI agent CLI.** Install the optional `drive` extra (`uv sync --locked --extra drive`), then configure, preview, schedule, or trigger an immediate upload:

```sh
uv run --locked python -B -m cm1b_install.drive_maintenance --vault "VAULT_PATH" config --folder-id "DRIVE_FOLDER_ID" --token-file "TOKEN_JSON" --keep 7
uv run --locked python -B -m cm1b_install.drive_maintenance --vault "VAULT_PATH" --dry-run run-now
uv run --locked python -B -m cm1b_install.drive_maintenance --vault "VAULT_PATH" set 23:45 --frequency weekly --weekday Sun
uv run --locked python -B -m cm1b_install.drive_maintenance --vault "VAULT_PATH" status
uv run --locked python -B -m cm1b_install.drive_maintenance --vault "VAULT_PATH" run-now
uv run --locked python -B -m cm1b_install.drive_maintenance --vault "VAULT_PATH" remove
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

### Choose the archive model, conversation sources, and schedule

In the desktop application, open **Settings → Maintenance model** for the selected vault. Choose any detected local command-line client — **Antigravity CLI (`agy`)**, **Codex CLI**, **OpenCode CLI**, or **Ollama** — or configure **OpenCode Go API** or an **OpenAI-compatible API**, then select a model, reasoning effort, any combination of **Conversations included in maintenance** (`Hermes`, `OpenClaw`, `Codex`, `Claude Code`, `Antigravity`, `OpenCode` — with live detection/profile badges and a **Select detected** shortcut), **Lookback window** (`7`, `14`, `30`, `60`, `90`, `180`, `365` days, custom day count, or `All history`), and (when Hermes is selected) the **Hermes report profile** (`Default profile` or any named profile under `profiles/`, such as `brain`). Both **Hermes** (`default` + `profiles/*`) and **OpenClaw** (`~/.openclaw`, `~/.openclaw-*`, `$OPENCLAW_STATE_DIR` / `$OPENCLAW_HOME`, across all `agents/*/sessions/*.jsonl` and optional `openclaw-agent.sqlite`) automatically scan **all profiles**. Expanding the lookback window only considers older unprocessed messages; already-processed sessions and message watermarks are never reprocessed. Use the **Archive maintenance schedule** controls in the same card to set its own cadence (`Daily`, `Twice daily`, `Weekly`, `Monthly`) and local time (for example `22:30`), completely independent from the local vault backup schedule. Every run also saves a readable local summary (`last-report.md`) accessible via **View report**.

Terminal / agent CLI for the dedicated archive maintenance schedule:

```sh
uv run --locked python -B -m cm1b_install.archive_schedule --vault "VAULT_PATH" set 22:30 --frequency daily
uv run --locked python -B -m cm1b_install.archive_schedule --vault "VAULT_PATH" status
uv run --locked python -B -m cm1b_install.archive_schedule --vault "VAULT_PATH" remove
uv run --locked python -B -m cm1b_install.archive_maintenance --vault "VAULT_PATH" --source-clients hermes,codex,antigravity --dry-run
```

The archive worker filters verbose tool blobs before model calls, applies deterministic secret/credential redaction, explicit Turkish/English opt-out handling (`SOURCE_OPTED_OUT`), practical schema/echo/grounding checks, and stops cleanly on upstream HTTP 429 / quota limits without advancing unprocessed session cursors. All vault writes use standard `expected_rev` concurrency checks, duplicate detection, and **Pending Notes** staging for ambiguous or duplicate-blocked items.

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

## Review a vault locally

Open **Wiki Gardener → Vault triage**, call **obsidian_vault_health** with **triage=true**, or run the CLI from the source directory.

Each source has its own candidate list. Review drafts in `Inbox/review/` stay out of AI matching. An AI suggestion must quote both notes. Compare the highlighted text and the proposed change before applying it. Matching quotes help you check the relationship, but you still decide whether it is useful. A normal repeat scan skips pending changes while both notes remain unchanged.

**Scan vault** processes eligible matches in small groups. Quick scan stays local. Smart review sends only unresolved matches to your maintenance model. Full review considers all eligible groups. Check the model before choosing **Start scan**. The first expanded review asks for fresh consent. **Stop AI** lets the current request finish. Scan again to continue. Unchanged groups with pending suggestions or no suggested changes can be skipped. Review suggestions before applying them. CLI users can limit requests with `--max-model-packets` or repeat the review with `--force-rescan`.

**Wiki Bahçıvanı → Kasayı tara** uygun notları küçük gruplar hâlinde işler. Hızlı tarama yereldir. Akıllı inceleme yalnızca belirsiz eşleşmeleri bakım modeline gönderir. Tam inceleme tüm uygun grupları değerlendirir. Genişletilmiş ilk taramada modeli kontrol edip **Taramayı başlat** seçeneğini kullanın. **AI’ı durdur** mevcut isteğin tamamlanmasını bekler. Devam etmek için yeniden tarayın. Değişmeyen ve sonucu hâlâ geçerli olan gruplar tekrar gönderilmez. Öneriler siz onaylayınca uygulanır.

~~~text
uv run --locked python -B -m cm1b_install.project_context --vault "VAULT_PATH" triage --stale-days 180
uv run --locked python -B -m cm1b_install.project_context --vault "VAULT_PATH" flag-note --note "NOTE_PATH.md" --flag useful
uv run --locked python -B -m cm1b_install.project_context --vault "VAULT_PATH" flag-note --note "NOTE_PATH.md" --flag outdated --session "SESSION_ID"
uv run --locked python -B -m cm1b_install.project_context --vault "VAULT_PATH" clear-feedback --note "NOTE_PATH.md"
~~~

The digest reads the current vault, pending draft metadata, local backup and Drive receipts, and SessionStart settings. It reports capped samples and checks the five most recent write manifests. Use **obsidian_undo_operation** with the operation ID to preview a rollback. Only **apply=true** requests an actual undo. Eligibility can change after the preview.

Set **review_after** or **review_at** to an ISO date. The earlier valid date wins. An undated note last edited at least 180 days ago is a review suggestion. Age alone never changes a note or its search rank. A partial scan may miss links and owners.

Project context and write preparation retain local counts for up to 2,048 recently surfaced note identifiers. The store contains hashes, counts, and timestamps. The optional **session** argument is hashed. No prompt or transcript goes into the usage store. Direct feedback also works without a session. Feedback records include a vault-relative note path, rating, optional explanation, and date. Use **useful**, **wrong**, **outdated**, or **duplicate**. Existing quality flags remain supported. Background routing and inventory scans do not count as views.

After successful archive maintenance, CM1B can cache local inventory and topic metadata in its private state directory. Opening Review rechecks file identities, modification times, sizes, protection settings, and the calendar date. The cache omits excerpts. A scan reloads them from the current notes. No model or plan is triggered by warming the cache.

Maintenance History shows snapshot freshness at the time of each run. A later Drive verification can cover an earlier local snapshot. Older receipts without a freshness field show an unknown state.

## Vault access

Set `OBSIDIAN_READ_ONLY=1` in a server connection's environment to expose only the nine read-only MCP tools. Remove the flag and reload the connection to restore ordinary capabilities. Keep personal vaults and team vaults on separate connections when they need different access. The [project folder search filter](project-memory.md) narrows retrieval results within a connection.


Review deferred drafts and verify their local backup from [Pending Notes](pending-notes.md). The daily local backup receipt records draft snapshot errors separately from the vault archive.

Maintenance History and new archive reports include aggregate reasons for proposals filtered during validation. These counts can include several facts in one proposal. Older receipts without a breakdown retain their original totals. Filtered text stays out of the report.
