<p align="center">
  <img src="docs/assets/cm1b-brand-hero.svg" alt="CM1B · Cross Memory One Brain. Many minds, one memory." width="896">
</p>

<p align="center">
  <a href="#platform-support"><img src="docs/assets/badges/platforms.svg" alt="Windows, Linux, and Apple Silicon macOS"></a>
  <a href="#quick-start"><img src="docs/assets/badges/python.svg" alt="Python 3.10 and later"></a>
  <a href="#connect-a-client"><img src="docs/assets/badges/mcp.svg" alt="MCP over stdio"></a>
  <a href="LICENSE"><img src="docs/assets/badges/license.svg" alt="MIT license"></a>
  <a href="https://mcp.liqiwa.com/s/canyrtcn--cross-memory-one-brain.html"><img src="https://mcp.liqiwa.com/badge.svg" alt="On MCP Radar"></a>
</p>

<h1 align="center">Cross Memory One Brain (CM1B)</h1>

CM1B gives your AI assistants a shared memory in **one local Obsidian vault**. Save a decision in Hermes, ask Codex why you made it next week, then open the original Markdown note in Obsidian. You choose which assistants can read or change your notes.

[Benchmarks](#benchmarks) · [Desktop downloads](#desktop-setup) · [Install with an agent](#install-with-an-agent) · [Desktop tour](#desktop-tour) · [Quick start](#quick-start) · [Connect a client](#connect-a-client) · [Troubleshooting](#troubleshooting)

## What you can do

- **Pick up where you left off.** Connect Hermes, Codex, Claude Code, Claude Desktop, Google Antigravity, OpenCode, DeepSeek Harness or OpenClaw. Check each connection in the desktop app. [Automatic connection updates](docs/upgrading.md#automatic-connection-updates) are on by default.
- **Find the original note.** Search across languages, aliases and links. Follow the result back to its source. You can add local or hosted embeddings for searches by meaning.
- **Choose what gets saved.** Set a client to read-only, save on request or [capture decisions as you work](docs/live-capture.md). With review-first capture, changes wait in **Pending Notes**.
- **Review a change before it lands.** Preview the exact text, ask your maintenance model for a second opinion, or approve, reject and revisit drafts yourself.
- **Keep the vault organized.** Use **Wiki Gardener** to find broken links and disconnected notes. Review suggested links before applying them and undo the last batch if needed.
- **Schedule [maintenance and backups](#daily-maintenance).** Choose which chat archives to review, verify local ZIP backups and optionally send backups to Google Drive.

Your files stay in the vault. Connected assistants and hosted AI services may receive note content when you use them. [Data and backups](#data-and-backups) · [Platform support](#platform-support) · [Verify the handoff](#verify-the-handoff)

## Install with an agent

Open this repository in Hermes, Codex, Claude Code, Google Antigravity, OpenCode, DeepSeek Harness, OpenClaw, or another agent with terminal access. You can also send the repository link with the request below. The agent needs a terminal on the machine that runs your MCP client. [Agent installation instructions](AGENTS.md)

```text
Install CM1B from this repository. Follow AGENTS.md to preview the setup,
connect my MCP client, and verify the connection. Use the vault path I give
you, or create a new local example vault.
```

Include your MCP client if it differs from the agent you're asking. For a Hermes install, include the path to your initialized Hermes profile. To make the core vault tools immediately available to the model, ask the agent to use `--hermes-direct-tools`. [Direct tool loading](#direct-tool-loading)

## How it works

[![Four clients connect to a local MCP server and share an Obsidian vault. Hermes saves a decision that Codex reads in a later session.](docs/assets/cm1b-system-map.svg)](docs/assets/cm1b-system-map.svg)

Each client launches CM1B as a local subprocess with the same vault path. The server reads and writes Markdown and searches note text and aliases, including Unicode text. Obsidian opens those same files. [Model Context Protocol transport](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports#stdio)

[![Brain-shaped network of linked sample notes about setup, handoffs, decisions, vault maintenance, releases, and recovery.](docs/assets/obsidian-graph-example.svg)](docs/assets/obsidian-graph-example.svg)

Each dot represents a fictional note. Wikilinks connect setup guides, client handoffs, decisions, vault maintenance, release checks, and recovery notes.

<details>
<summary>How CM1B searches and protects notes</summary>

Search updates its index as notes change. It ranks titles, aliases, incoming link text and note contents with BM25F. It also accounts for spelling variations and nearby terms. Optional TM2C2 hybrid search combines these matches with embedding results.

Before writing, an assistant can check project context and look for an existing note to update. CM1B checks revisions to avoid overwriting newer edits and protects externally managed boards. [Note protection and graph health](#note-protection-and-graph-health)

</details>

## Everyday workflows

- **Weekly planning.** Review unfinished tasks, plan recurring errands, and save your priorities for the week.
- **Appointments and follow-ups.** Save prep notes and questions with Hermes, then find them in Codex before the appointment. Record follow-up actions in the same note afterward.
- **Trip planning.** Keep itinerary ideas, booking details, and open tasks together so you can pick up where you left off.

## Benchmarks

All **CM1B v1.30.0** results below are measured live over MCP stdio (retrieval only — no answer-generation LLM) across three configurations: with the local **Qwen3-Embedding-0.6B** embedding model, with the local **BGE-small-en-v1.5** embedding model, and with **no embedding model** (pure stdlib lexical search). Every scorecard explicitly discloses each system's embedding mode and model, including systems with **no embedding support**.

### LoCoMo (1,533 questions · 10 conversations)

CM1B v1.30.0 sweeps the top five ranks on LoCoMo — reaching **84.21% All@5 / 77.82% Hit@1 / 42.30% Multi-source All@5** with the **Qwen3-Embedding-0.6B** embedding model, **82.39% All@5 / 75.47% Hit@1** with the **BGE-small** embedding model, and **81.21% All@5 / 74.95% Hit@1** at **16.8 ms** median latency with **no embedding model at all**.

[![LoCoMo retrieval results for CM1B v1.30.0 (Qwen3-0.6B embedding model, BGE-small embedding model, and pure lexical with no embedding model) vs comparison profiles, ranked by All@5.](docs/assets/benchmarks/v1.30.0/locomo.png)](docs/assets/benchmarks/v1.30.0/locomo.png)

### MemoryAgentBench (275 questions · Conflict Resolution & 197K Accurate Retrieval)

CM1B v1.30.0 leads every configuration at **98.55% All@5** and **81.82%–87.27% Hit@1** (up to **88.02% Hit@1 / 99.48% All@5** on Conflict Resolution and **87.95% Hit@1 / 97.59% All@5** on 197K Accurate Retrieval), both with embedding models and with pure lexical search.

[![MemoryAgentBench retrieval results for CM1B v1.30.0 (no embedding model, Qwen3-0.6B embedding model, and BGE-small embedding model) vs comparison profiles, ranked by All@5.](docs/assets/benchmarks/v1.30.0/memoryagentbench.png)](docs/assets/benchmarks/v1.30.0/memoryagentbench.png)

### LongMemEval-S (30 questions · 6 memory categories)

CM1B v1.30.0 reaches **100.00% All@5** (**30/30**) with both the **BGE-small** (**93.33% Hit@1**) and **Qwen3-Embedding-0.6B** (**90.00% Hit@1**) embedding models, and **96.67% All@5 / 90.00% Hit@1 / 100.00% All@10** at **21.8 ms** median latency with **no embedding model**.

[![LongMemEval-S retrieval results for CM1B v1.30.0 (BGE-small embedding model, Qwen3-0.6B embedding model, and pure lexical with no embedding model) vs comparison profiles, ranked by All@5.](docs/assets/benchmarks/v1.30.0/longmemeval-s.png)](docs/assets/benchmarks/v1.30.0/longmemeval-s.png)

### Writing, Governance & Scale (v1.31.0 · 16 live dimensions · 6 multilingual vaults)

Evaluated live across six independent multilingual vaults (**EN** wiki, **DE** PARA, **FR** flat, **JA** Zettelkasten, **ES** Kanban, **RU** Cyrillic) with zero invalid runs and strict payload equivalence at 100 and 1,000 notes. **CM1B v1.31.0** passes **16/16** write-safety, curation, and governance dimensions while running 1,000-note MCP stdio search at **94.5 ms** p50, prewarmed triage at **75.2 ms** (`36×` faster than cold), and unbound session-hook orientation at **1.9 ms** (`O(1)`). Missing features outside a competitor's tool surface are explicitly labeled `N/A · absent` rather than `FAIL`.

[![Writing & Governance live benchmark comparing CM1B v1.31.0 (16/16 PASS) against AvenoxBeyin V3, Basic Memory, and MCPVault across 16 write-safety, curation, and multi-vault dimensions.](docs/assets/benchmarks/v1.31.0/writing-governance-v1.31.0.png)](docs/assets/benchmarks/v1.31.0/writing-governance-v1.31.0.png)

[![Scale & Latency live benchmark comparing CM1B v1.31.0 against MCPVault, Basic Memory, and AvenoxBeyin V3 at 100 and 1,000 notes with strict transport separation.](docs/assets/benchmarks/v1.31.0/writing-latency-scale-v1.31.0.png)](docs/assets/benchmarks/v1.31.0/writing-latency-scale-v1.31.0.png)

### MCP integrations and tool use

CM1B passed **12 of 13 tasks on the first attempt** and **13 of 13 across attempts**. The first pass allowed four model requests per task and 800 output tokens per response for every product. Only budget-limited attempts got one retry with up to eight requests and 2,000 output tokens per response. CM1B's retry completed the retraction task without calling a tool.

[![Tool choices, first-pass results, retries and model usage for CM1B, Basic Memory, MCPVault and AvenoxBeyin](docs/assets/benchmarks/v1.31.5/integration-tasks-v1.31.5.png)](docs/assets/benchmarks/v1.31.5/integration-tasks-v1.31.5.png)

CM1B's integration checks improved from **11/17 to 17/17**. All four products found the expected note on **60/60** literal lookups per snapshot. MCPVault had the fastest median MCP lookup at 10.49 ms, followed by CM1B at 12.97 ms. The CLI figures include process startup.

[![CM1B regression checks and Windows lookup latency across two snapshots](docs/assets/benchmarks/v1.31.5/integration-latency-v1.31.5.png)](docs/assets/benchmarks/v1.31.5/integration-latency-v1.31.5.png)

The [method and results](docs/integration-benchmarks.md) cover Windows tests of the **1.31.5 development build** with Muse Ember 1.1 and a separate timing comparison against 1.31.0. These measurements predate the 1.32.0 desktop changes.

*Development is ongoing. Results may change as the software and evaluation methods improve.*

[See the full tables, metric definitions, and evaluation setup](docs/benchmarks.md).

## Desktop tour

See how a draft becomes part of the Atlas sync policy. Review the highlighted change, select **Approve**, then choose **Save** to update the Markdown file.

<p align="center">
  <img src="docs/assets/desktop/from-draft-to-note.gif" width="896" alt="In Pending Notes, a reviewer previews the offline editing rule in green, approves it and saves it to Atlas/Sync policy.md. CM1B verifies the update.">
</p>

[Full-size GIF (14 seconds)](docs/assets/desktop/from-draft-to-note.gif) · Recorded in CM1B with a fictional project and a sample vault.

<details>
<summary>Explore four desktop screenshots</summary>

| Review a draft before saving | Revisit a rejected draft |
| --- | --- |
| [![Pending Notes showing an offline sync decision](docs/assets/desktop/pending.png)](docs/assets/desktop/pending.png) | [![Rejected drafts with a preview and actions to reopen or archive](docs/assets/desktop/rejected.png)](docs/assets/desktop/rejected.png) |
| **Check links with Wiki Gardener** | **Choose which notifications to receive** |
| [![Vault triage with isolated notes](docs/assets/desktop/garden.png)](docs/assets/desktop/garden.png) | [![Desktop settings for language, startup and alerts](docs/assets/desktop/settings.png)](docs/assets/desktop/settings.png) |

</details>

## Quick start

Choose a [desktop package](#desktop-setup) for a bundled installation. For a [source installation](#command-line-setup), install uv and 64-bit Python 3.10 or later, then run the commands from the source root containing `setup.py` and `uv.lock`. Keep the installation path stable and store vaults, client profiles and backups separately. Select the folder containing `.obsidian` when using an existing vault. [Install uv](https://docs.astral.sh/uv/getting-started/installation/) · [Download Obsidian](https://obsidian.md/download)

### Desktop setup

Download either the **native installer** or the **portable archive** for your OS from [Releases](https://github.com/canyrtcn/cross-memory-one-brain/releases):

- **Windows x64:** `CM1B-Setup-x64.exe` (user-level Inno Setup installer, no admin required) or portable `CM1B-Windows-x64.zip` (`CM1B.exe`).
- **macOS (Apple Silicon / Intel):** `CM1B-macOS-arm64.dmg` / `CM1B-macOS-x64.dmg` (drag `CM1B.app` into **Applications**) or portable `.zip`.
- **Linux x64:** `CM1B-Linux-x64.deb` (`sudo apt install ./CM1B-Linux-x64.deb`) or portable `CM1B-Linux-x64.tar.gz` (`CM1B` + `install-desktop.sh`).

Every package bundles Python, Tk, and all locked dependencies — no external runtime required. [Downloads](https://github.com/canyrtcn/cross-memory-one-brain/releases) · [Desktop package guide](docs/launchers.md)

From a source checkout, use this command with Tk-enabled Python.

```text
uv run --locked python -B -m cm1b_install.desktop
```

1. Select a **Target vault** or use **Choose folder** to browse for an Obsidian vault.
2. Open **Integrations** and select an app to see its connection and next step. Use **Connect** in its row to set it up, **Switch vault** to change an active connection, or **Disable** and **Enable** to pause and restore it.
3. Reopen the app or reload its MCP servers. Select **Test connection** and confirm the tools in the client. **Configured** means the entry exists. The test opens a separate process and reports the last recorded tool discovery when available. [Connection checks and benchmarks](docs/integration-benchmarks.md)
4. Use **Chat capture** to switch to **Review first** for drafts or **Read-only** to remove all write tools. [Capture modes](docs/live-capture.md)

The window manages local MCP settings for Codex, Claude Desktop, Claude Code, Hermes, Antigravity, OpenCode, DeepSeek Harness, and OpenClaw. It uses user settings for Codex, Claude Code, Antigravity, and OpenClaw, and the initialized profile selected by `HERMES_HOME` or the platform default for Hermes. Use a separate Hermes profile when connecting another vault alongside a managed profile with backup settings. Use the [client instructions](#connect-a-client) for project-specific settings or optional Hermes maintenance and direct tool loading.

Open **Pending Notes** in the same window to review a maintenance draft, choose its destination, and track whether it has been saved, and open **Maintenance History** to inspect scheduled and manual backup/archive runs, created or updated notes, and structured error details. The [review guide](docs/pending-notes.md) covers the terminal menu, notifications, window controls, and backup recovery.

[AI review](docs/pending-notes.md#optional-ai-review) lets you ask the selected maintenance model about one, several or all local pending drafts. Start with suggestions, or explicitly allow verified writes after backup. [Startup and tray settings](docs/launchers.md#sign-in-and-system-tray) control sign-in, closing the window and notifications.

Open **Settings** for language, independent **Local vault backup** and **Google Drive backup** schedules, **Maintenance model** (with configurable lookback window and multi-source conversation selection across Hermes, OpenClaw, Codex, Claude Code, Antigravity, and OpenCode), and **Additional embedding model** (local or API). Use **Updates** to check for a stable release. Windows Setup installs the new version alongside the previous one so connected apps can keep working. [Maintenance model guide](docs/maintenance.md#choose-the-archive-model-conversation-sources-and-schedule) · [Upgrade and rollback guide](docs/upgrading.md)

To try the app with disposable vaults, draft notes, and settings, run `CM1B.exe --sandbox` from the Windows x64 package, `CM1B.cmd --sandbox` from the source ZIP, or this command from a source checkout.

```text
uv run --locked python -B -m cm1b_install.desktop --sandbox
```

### Integrations and prompts (Bağlantılar ve onaylar)

**Integrations** shows each choice in the main window. Press **Esc** to dismiss the current step.

**Bağlantılar** ekranında seçiminizi aynı pencerede yapın. **Esc** ile o adımdan vazgeçebilirsiniz.

| [English guide](docs/upgrading.md#connection-steps) | [Türkçe rehber](docs/upgrading.md#masaüstü-bağlantıları) |
| --- | --- |
| **Connect only** lets you save on request. **Connect with auto-save** also lets the agent save confirmed details. **Go back** leaves settings unchanged. | **Sadece bağlan** ile siz istediğinizde not kaydedilir. **Bağlan ve otomatik kaydı aç** ile ajan doğruladığınız bilgileri de kaydedebilir. **Vazgeç** ayarları korur. |
| **Update** refreshes one saved connection. **Update all** lists eligible apps for confirmation. Each keeps its saved vault. | **Güncelle** tek bağlantıyı yeniler. **Tümünü güncelle** uygun uygulamaları onayınıza sunar. Her uygulamanın kayıtlı kasası korunur. |
| **Codex** shows the version in use and the saved version. **Restart now** reopens Desktop after confirmation. **Save for later** leaves it running. CM1B can refresh a supported CLI connection without closing the terminal. | **Codex** kartında çalışan ve kayıtlı sürümü karşılaştırın. **Şimdi yeniden başlat** onayınızla masaüstünü kapatıp açar. **Kaydet ve ertele** açık oturumu korur. Desteklenen CLI bağlantısı terminal kapanmadan yenilenebilir. |
| Automatic updates for existing connections and desktop reminders default to on. CM1B can wait in the tray until apps close. **Quit CM1B** pauses checks until next launch. | Otomatik bağlantı güncellemeleri ve hatırlatmalar varsayılan olarak açıktır. CM1B tepside de çalışır ve uygulamalar kapanınca tekrar dener. **Tamamen çık** denetimleri sonraki açılışa kadar durdurur. |
| **Hermes** needs a [gateway restart](docs/upgrading.md#hermes-restart) to switch. Choose **Update only** to defer. A shared gateway needs separate approval and stays open while any profile is busy. | **Hermes** için [ağ geçidini yeniden başlatın](docs/upgrading.md#hermes-onayları). **Yalnızca kaydet** ile erteleyebilirsiniz. Ortak ağ geçidi için ayrıca onayınız istenir. Herhangi bir profilde iş sürüyorsa ağ geçidi açık kalır. |

### Command-line setup

Both command-line routes use `../CM1B Example Vault` as a new vault beside the source directory. Supply your vault's path to reuse it. After setup, use **Open folder as vault** in Obsidian and follow [Connect a client](#connect-a-client) for your client.

#### Automatic setup (prototype)

Preview the resolved vault path and the folders the installer would create. The command first syncs the project's Python environment from `uv.lock`. [uv locking and syncing](https://docs.astral.sh/uv/concepts/projects/sync/#automatic-lock-and-sync)

```text
uv run --locked python -B setup.py --quick-start --vault "../CM1B Example Vault" --dry-run
```

Apply after reviewing the preview.

```text
uv run --locked python -B setup.py --quick-start --vault "../CM1B Example Vault" --apply
```

The installer creates any missing `Inbox/`, `wiki/`, `boards/`, and `Logs/` directories. It checks those directories, saves a test note in a temporary vault, and searches for and reads the note from a second MCP process. It prints the client settings after the checks pass. If verification fails, it rolls back the empty directories created during that run.

Use these settings to register Codex, Antigravity, or Claude Code in the client. For an automatic install into a selected Hermes profile, see [Hermes](#hermes).

#### Manual setup

Install the locked dependencies and preview the vault setup.

```text
uv sync --locked
uv run --no-sync python -B setup.py --vault "../CM1B Example Vault" --vault-only --dry-run
```

Review the resolved path, apply, and run verification.

```text
uv run --no-sync python -B setup.py --vault "../CM1B Example Vault" --vault-only --apply
uv run --no-sync python -B verify.py --vault "../CM1B Example Vault" --vault-only
```

When verification passes, print the client settings.

```text
uv run --no-sync python -B setup.py --vault "../CM1B Example Vault" --print-mcp-config
```

## Platform support

[![Supported platforms and MCP clients for CM1B. Windows, Linux, and macOS; Claude Code, Codex, Hermes, Antigravity, Claude Desktop, OpenCode, DeepSeek Harness, and OpenClaw.](docs/assets/platform-support.png)](docs/platform-support.md)

| Operating system | Terminal for setup | Default Hermes profile | File locking |
| --- | --- | --- | --- |
| Windows | PowerShell | `%LOCALAPPDATA%\hermes` | Win32 named mutex |
| Linux | Bash | `~/.hermes` | `fcntl.flock` |
| macOS (Apple Silicon) | zsh or Bash | `~/.hermes` | `fcntl.flock` |

`uv sync --locked` installs the dependencies from `uv.lock`. The Python installer resolves native filesystem paths and emits an absolute executable path and a separate argument array for each client to launch the server. In WSL, run the client and Python in the same OS environment. [Platform details](docs/platform-support.md)

CI runs on Windows, Ubuntu, and Apple Silicon macOS with Python 3.10 and 3.14. Intel macOS needs a local build of the same locked `cryptography` dependency. The CI source-build job uses macOS 15 Intel and Python 3.14. [Intel macOS setup](docs/platform-support.md#intel-macos-source-installation) · [CI workflow](.github/workflows/ci.yml)

## Connect a client

Both vault setup routes print an `obsidian` entry under `mcpServers`. For the commands below, take `PYTHON_PATH` from `command` and take `SERVER_PATH` and `VAULT_PATH` from `args`. Use the literal paths in your shell and preserve the generated escaping when editing JSON. New Codex entries use CM1B. Most other clients use cm1b. Hermes uses the installer-managed name `obsidian`.

[Codex CLI](#codex-cli) · [Google Antigravity](#google-antigravity-cli-and-ide) · [Claude Code](#claude-code) · [Claude Desktop](#other-stdio-mcp-clients) · [Hermes](#hermes) · [OpenCode, DeepSeek Harness, and OpenClaw](docs/platform-support.md#opencode-deepseek-harness-and-openclaw)

### Codex CLI

```text
codex mcp add CM1B -- "PYTHON_PATH" -B "SERVER_PATH" --vault "VAULT_PATH"
codex mcp get CM1B
```

Open a new session and check `/mcp`. The command writes a user-level entry. For a trusted project's own entry, use `[mcp_servers.CM1B]` in its `.codex/config.toml` with the same executable and argument array. Keep machine-specific paths private. [Codex MCP setup](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)

### Google Antigravity CLI and IDE

Merge the generated entry into `mcpServers`. Rename the entry to `cm1b` and keep its generated `command` and `args` alongside existing entries.

- **CLI** uses `.agents/mcp_config.json` in the workspace or `~/.gemini/config/mcp_config.json` for all workspaces. Open `/mcp` to reload and check the connection.
- **IDE** opens the config from **MCP Servers → Manage MCP Servers → View raw config**. Current builds share the global and workspace paths above. If an older IDE opens a different file, select **Legacy IDE settings** in CM1B or edit the file the IDE opens. Check the connection in the MCP server list. [Antigravity MCP setup](https://antigravity.google/docs/mcp?tab=cli)

### Claude Code

Run these commands in the project where you want to use the vault.

```text
claude mcp add --scope local --transport stdio cm1b -- "PYTHON_PATH" -B "SERVER_PATH" --vault "VAULT_PATH"
claude mcp get cm1b
```

Use `--scope user` to share the connection across your projects on this machine. Check `/mcp` from the intended project and follow any client prompts. [Claude Code MCP setup](https://code.claude.com/docs/en/mcp)

### Hermes

Initialize a Hermes profile. Close that profile's sessions and gateway before applying the setup. Replace `PROFILE_PATH` with the profile directory containing `config.yaml` and `VAULT_PATH` with the selected vault path. [Hermes installation and paths](https://hermes-agent.nousresearch.com/docs/getting-started/installation)

#### Automatic Hermes setup (prototype)

The profile path selects Hermes setup in the automatic flow. Run the first command to review the vault and profile paths, then run the second to install and verify the integration.

```text
uv run --locked python -B setup.py --quick-start --vault "VAULT_PATH" --hermes-home "PROFILE_PATH" --dry-run
uv run --locked python -B setup.py --quick-start --vault "VAULT_PATH" --hermes-home "PROFILE_PATH" --apply
```

#### Manual Hermes setup

Install the dependencies described in [Manual setup](#manual-setup), then preview and apply. When `--hermes-home` is omitted in this flow, the installer uses `HERMES_HOME` or the platform default, `%LOCALAPPDATA%\hermes` on Windows and `~/.hermes` on Linux and macOS.

```text
uv run --no-sync python -B setup.py --vault "VAULT_PATH" --hermes-home "PROFILE_PATH" --dry-run
uv run --no-sync python -B setup.py --vault "VAULT_PATH" --hermes-home "PROFILE_PATH" --apply
```

Both flows install the integration files, register the `obsidian` server in `config.yaml`, and add a managed block to `SOUL.md`. The installer can adopt an existing desktop app connection to the same vault. It backs up changed profile files and verifies the installed integration. Add `--skip-soul` to both commands to skip the block. Add `--with-cron` to both commands to schedule maintenance and backups with a compatible Hermes CLI. If the preview reports missing cron options, upgrade Hermes or apply the core integration without `--with-cron`. Open a new session after applying. [Hermes MCP](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp) · [Hermes scheduled tasks](https://hermes-agent.nousresearch.com/docs/user-guide/features/cron)

To verify a Hermes installation separately, pass the same profile and prompt options you used during setup. For example, when you opted out of the managed prompt, run

~~~text
uv run --locked python -B verify.py --vault "VAULT_PATH" --hermes "PROFILE_PATH" --skip-soul
~~~

#### Direct tool loading

Add `--hermes-direct-tools` to either setup flow to give the model the full schemas for `obsidian_search`, `obsidian_read_note`, and `obsidian_save_note` as soon as the session starts. The model can call them directly without loading a skill or discovering them through Tool Search. Use `--skip-soul` as shown to skip the managed prompt block.

```text
uv run --locked python -B setup.py --quick-start --vault "VAULT_PATH" --hermes-home "PROFILE_PATH" --hermes-direct-tools --skip-soul --dry-run
uv run --locked python -B setup.py --quick-start --vault "VAULT_PATH" --hermes-home "PROFILE_PATH" --hermes-direct-tools --skip-soul --apply
```

Selective loading with Tool Search active requires a Hermes build that supports `tools.tool_search.keep`. The installer adds any missing entries to that list. For earlier Hermes builds, `--hermes-direct-tools=all` turns off Tool Search for the selected profile and sends the full schemas of all enabled tools. Open a fresh Hermes session after applying. [Hermes Tool Search](https://hermes-agent.nousresearch.com/docs/user-guide/features/tool-search)

### Other stdio MCP clients

For Claude Desktop, use the desktop connection manager described in [Desktop setup](#desktop-setup). For OpenCode and DeepSeek Harness, follow the [client-specific setup and rollback guide](docs/platform-support.md#opencode-deepseek-harness-and-openclaw).

Add a local stdio server in your client's MCP settings. Use the generated `command` as the executable and pass `args` as separate arguments. If the client uses `mcpServers` JSON, merge the generated entry alongside your existing servers. Reload MCP or open a new session to check that the Obsidian tools are available.

## Verify the handoff

Ask one client to save a test note to `Inbox/cm1b-test.md` using its MCP tools. In another connected client, search for the note by title and read it back. Both clients must point to the same vault. You can also open the file directly in Obsidian.

For a question whose answer spans several notes, call `obsidian_search` with `"evidence": true`. Read the `answer_sources` paths first, then use other ranked results to fill gaps. Check the person, event and time in the source before making a claim. Use the default ranking for a single note or a direct lookup. Text search remains available when the semantic provider is unavailable.

For hybrid semantic + lexical search, open **Settings → Additional embedding model** to configure either a **local embedding server** (`Ollama`, `Local OpenAI-compatible` such as LM Studio, llama.cpp, or vLLM) or a **remote API provider** (`Google AI Studio / Gemini`, `OpenAI`, `OpenRouter`, `Voyage AI`, `Cohere`, `Mistral AI`, or `Custom OpenAI-compatible API`). Use **List models** to discover available models, **Test model** to probe embeddings, and **Build index and enable** to create a managed `contextual-v2` index stored outside the vault (API keys stay in owner-only storage outside the vault and index). Search automatically uses full TM2C2 aligned-chunk hybrid fusion when enabled and falls back cleanly to pure lexical search if the endpoint is unavailable. See [local embedding models](docs/local-embeddings.md) for compatibility and the command-line workflow.

For CLI-driven index builds or supplemental loopback indexes, use `uv run --locked python -B -m tools.build_supplemental_index --vault "VAULT_PATH" --endpoint http://127.0.0.1:PORT --model MODEL_NAME`. The index is bounded to 32 MiB, skips draft and superseded statuses, stores paragraph/heading-aligned `contextual-v2` chunks with character spans under `--format auto`, and reuses unchanged entries on rebuild.

For a specific claim, request a focused excerpt with `"passage": {"person": "Riley", "event": "pilot review", "time": "2026-06-12"}`. Include at least one literal anchor from the question or a source. The tool looks for them in one sentence on a source line and returns the intact paragraph when it fits. A returned `passage` gives verbatim text and a character range `[start, end)` in the revision `rev`, using the same offsets as `obsidian_read_note`. Read the surrounding note if the quote is missing or leaves attribution, event status, or timing unclear.

Open **Integrations** to connect **Codex**, **Claude Code**, **Claude Desktop**, **Hermes**, **Antigravity**, **OpenCode** (v2), **DeepSeek Harness** (desktop profile), or **OpenClaw**, choose whether to allow confirmed takeaways, then reload the tools or reopen that client when ready. [Platform setup and rollback](docs/platform-support.md#opencode-deepseek-harness-and-openclaw)

[Connection buttons and prompts · Bağlantılar ve onaylar](#integrations-and-prompts-bağlantılar-ve-onaylar) · [Automatic upgrades and exceptions](docs/upgrading.md#automatic-connection-updates)

In **Integrations**, select a connected client and open **Chat capture**. Choose **Automatic** to let the agent save confirmed takeaways, **Decisions and projects only** for a narrower scope, **Review first** to queue takeaways, or **Manual** to pause it. CM1B also manages a matching marker-bounded English live-capture rule block in each supported client's local instruction file (`AGENTS.md`, `CLAUDE.md`, `SOUL.md`, or `GEMINI.md`) and removes only that block when capture is paused or disabled. Restart the client. Ambiguous matches appear in **Pending Notes**. [Live capture and corrections](docs/live-capture.md).

### Project memory in a shared vault

For a bound checkout, [preview or create a project instruction file](docs/project-memory.md#give-a-new-checkout-project-instructions). For manual setup, give each code repository a stable folder such as `wiki/projects/checkout-api`. Put that folder in the repository's `AGENTS.md` for Codex or `CLAUDE.md` for Claude Code so the agent can load the right context when a new session starts.

- Open the project's overview by its exact path. For a specific question, pass the project folder as `folder` to `obsidian_search` and read the returned note paths.
- Save durable decisions, verified test results, and handoffs under that folder when the project has something new to retain. Include a Git commit or pull request as evidence when available.
- Before extending an existing note, read it and pass its `rev` as `expected_rev` to `obsidian_update_note`.

The folder scopes search results. To isolate client access, configure a separate vault for that client.

Use the optional Git project memory command to bind a checkout, record a verified checkpoint, or load a short startup brief. Linked worktrees share the binding. [Git project memory and startup hooks](docs/project-memory.md)

## Daily maintenance

Schedule independent **Local vault backup**, **Google Drive backup**, and **Conversation archive maintenance** jobs (Daily, Twice daily, Weekly, or Monthly) directly from the desktop **Settings** screen, from setup, or with an agent CLI, and review every scheduled or manual run in **Maintenance History**. The [daily maintenance guide](docs/maintenance.md) covers host schedulers across Windows/macOS/Linux, lookback windows, multi-source conversation scanning, and choosing a maintenance model. For a one-off backup and archive verification, see [Data and backups](#data-and-backups).

## Disable or uninstall

| Client | Disable | Remove the connection |
| --- | --- | --- |
| Codex CLI | Set `enabled = false` in the active `[mcp_servers.CM1B]` table, then start a new session. | Use the original name on older profiles. For a CLI-added user entry, run `codex mcp remove CM1B`. For a manual entry, remove its table in the same scope. |
| Antigravity | Set `"disabled": true` on the `cm1b` entry and reload MCP. | Remove that entry from the config you edited and reload. |
| Claude Code | Toggle the server off in `/mcp` for the current project. | From the project, run `claude mcp remove cm1b --scope local`, or use `--scope user` for a user entry. |
| Hermes | Set `enabled: false` under `mcp_servers.obsidian` and reload MCP or restart the profile session and gateway. Pause the CM1B jobs by ID if you enabled scheduling. | Remove the CM1B server entry and the installed block between the `OBSIDIAN-BRAIN` markers in `SOUL.md`, if present. Remove the CM1B jobs by ID if you enabled scheduling. |

For a full Hermes uninstall, close the selected profile's sessions and gateway. Find the integration files under `skills/obsidian-brain/` and `scripts/` using the installer’s `payload_mapping` as a reference. Compare the profile's timestamped backups and remove only files created for this integration. Retain any backup settings needed to locate your archives. [Installer file mapping](cm1b_install/setup_cli.py) · [Upgrade and rollback guide](docs/upgrading.md)

After disconnecting clients and stopping any scheduled jobs, close their sessions. Remove the source directory and its `.venv` when no client or job needs them. Keep the vault and backups.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| `FastMCP` import error or missing Python modules | Run `uv sync --locked` from the source directory again. Regenerate the config so the client uses that environment's Python. CM1B currently expects MCP 1.x. |
| Server fails to start | Confirm the absolute Python and script paths still exist. Regenerate the configuration if you moved the source or its environment. Review the client's MCP logs and restart or reload the client. |
| Tools absent or disabled | Confirm the config scope, selected profile, and project trust state. Start a fresh session when the client reads config at startup. For direct loading in Hermes, check the profile's Tool Search settings and whether your build supports the selected mode. |
| Agents see different notes | Compare the resolved vault path in each connection. Confirm the client and the server use the same operating-system environment, especially with WSL or a remote workspace. |
| No semantic results | Text search is available immediately. Semantic search needs a compatible existing index and a reachable embedding endpoint. Set `OBSIDIAN_SEARCH_SEMANTIC=0` in the server's environment for text-only search. |
| Write or lock error | Check permissions on the vault and lock location. Retry on a local filesystem with support for locking, atomic replacement, and hard links. [Platform support](docs/platform-support.md) |

## Note protection and graph health

CM1B treats `boards/`, `dashboards/`, and notes marked as generated or externally managed as read-only. To protect additional notes, run this command from the checkout to locate the optional per-vault settings file outside the vault.

```text
uv run --locked python -B -c "from pathlib import Path; from payload.mcp.vault_ops import protection_path; print(protection_path(Path('VAULT_PATH')))"
```

Create the parent directory if needed and save a UTF-8 JSON object at that path. Both lists use vault-relative paths. The settings apply on the next write. Invalid settings block writes until corrected.

```json
{
  "protected_folders": ["Imported/"],
  "protected_documents": ["wiki/Status Panel.md"]
}
```

Check `obsidian_vault_health` under `curation` for unresolved structural links, ownership conflicts, and supersession conflicts. Only a resolved, compatible parent counts toward decision ownership. An active successor can supersede a decision. Missing status defaults to active for older notes. Conflicting claims and cycles leave active decisions visible for review.

## Data and backups

- A connected client can read and write Markdown in the selected vault. Connect clients you trust, and keep credentials outside the vault and source tree. Keep machine-specific MCP settings out of shared commits.
- MCP transport is local stdio. A cloud-backed client can send note content or maintenance context to its model provider. A configured external embedding endpoint can receive search queries when semantic search is active.
- Create a local backup with `uv run --no-sync python -B payload/scripts/vault_backup.py --vault "VAULT_PATH"`. Repeat with `--verify` to check the latest archive. The default destination is a vault-specific folder under `Backups/auto/` alongside the vault. On Linux and macOS, each backup run restricts this directory to its owner and creates archives with mode `0600`. On Windows, keep the unencrypted ZIPs in a folder protected by your account's filesystem permissions.
- Drive backup is optional. Install its dependencies with `uv sync --locked --extra drive`. Use `uv run --no-sync python -B payload/scripts/vault_drive_backup.py --vault "VAULT_PATH" --dry-run` to review the archive before supplying a private Drive folder and an authorized-user OAuth file. The script checks access before and after sending the ZIP. A failed new upload is permanently deleted. Exit code `3` reports the Drive file ID when deletion could not be confirmed.

## Further reading

- [Platform support](docs/platform-support.md)
- [Upgrade and rollback](docs/upgrading.md)
- [Changelog](CHANGELOG.md)
- [Contributing](.github/CONTRIBUTING.md)

## License

CM1B is released under the MIT license. See [LICENSE](LICENSE) for details.
