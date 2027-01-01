# Changelog

## 1.33.0 (2027-01-01)

- Select an archive run in Maintenance History to see its own report, the lines added to each new or updated file, and drafts held for review. Wiki Gardener keeps the last scan counts even when there are no suggestions.
- Archive maintenance checks for one-time instructions before saving standing rules. Account-switching requests that could expose someone else's identity stay in manual review.
- Read project notes, decisions and linked projects together in Memory. Search inside notes, see matching lines and page through the original text. This view does not inject context into conversations.
- Compare potential inconsistencies in Memory → Projects → Review. Wiki Gardener can propose a single dated field correction with a preview and undo. Related version numbers are hints only.
- Distinguish confirmed installations from releases, candidates and plans during maintenance. Exclude private notes from maintenance candidates and Gardener packets.
- Filter automated review inputs before archive extraction. Preserve source dates and retry failed imports behind new conversations. Open maintenance settings directly from History.
- Keep privacy requests and decisions that follow embedded conversation data. Require a direct, unambiguous reply before treating an assistant suggestion as confirmed.
- Refresh a uniquely matched, dated summary field on explicit confirmation in automatic mode. Preserve the old value and undo history. Filter automated logs after the model limit and check delayed Hermes receipts without resending reports.
- Flag repeated outdated version references together, skip repeated project names and commands, and hold unsupported preferences and causal claims for manual review.
- Link new project captures through a bound workspace. Review unassigned captures in Memory and confirm their project in Wiki Gardener without moving notes.
- Shorten MCP tool descriptions and let agents capture a decision directly for an explicitly named project. Require a path when one project's filename matches another project's title.
- Keep unsupported explanations pending while allowing a separately confirmed dated field to update. AI review can point out what to verify without approving the draft.
- Keep enabled Windows archive tasks on the active package when automatic connection updates are enabled, preserving the existing schedule.
- Optionally track recent MCP outcomes and search counts per connection on this device.
- Add six optional shortcuts and five more built-in recipes. Keep custom MCP recipes. Review shortcut installation and removal in Memory or from the command line.
- Keep the connection status visible in narrow windows. Include v1.32.4 managed file hashes for upgrades.

## 1.32.4 (2026-12-31)

- Detect sessions using another installation of the same release. Offer to restart Codex Desktop now or later and keep current CLI connections running.
- Show a centered, branded switch prompt when an older desktop is running. Separate saved settings from active sessions and put Hermes restart and client settings refresh directly on the connection card.
- Give unassigned workspaces a read-only recovery path without treating a filename as a project binding. Existing context fields and session hooks retain their meaning.
- Restore missing discovery IDs on connection refresh and keep older active MCP sessions visible when another session connects. Preserve capture preferences and disabled registrations.
- Recognize the 1.32.2 and 1.32.3 server files during migration. Detect an older CM1B desktop still running in the tray and guard against a stale package moving connections back.
- Build the Linux desktop and its Xft-enabled Tk on Ubuntu 22.04 so Integrations can open on systems with glibc 2.35.

## 1.32.3 (2026-12-30)

- Use bundled fonts for desktop text, headings and fixed-width text on Windows, macOS and Linux. Align control styling and text sizing across display scales.
- Render Turkish characters and scalable text in the Linux packages using Xft. Check the bundled fonts after relocating the app.
- Store duplicate Linux dependency files as separate copies so the updater can unpack the archive with its existing safety checks.

## 1.32.2 (2026-12-30)

- Review eligible Wiki Gardener matches in small groups without a ten-group cutoff. Confirm the model inside the app and stop further requests without losing completed suggestions.
- Keep each note's best candidates visible to Wiki Gardener. AI suggestions now show supporting text from both notes. Repeated scans skip unchanged pending suggestions.
- Choose how to connect, save notes and restart Hermes inside the Integrations screen. English and Turkish buttons name each action. Press Esc to leave the current step.
- Keep recognized connections up to date by default. Retry after apps close without a time limit, or use Update all while working.
- Start new installations in the tray at sign-in and notify about outstanding connection changes. Preserve saved preferences.
- Update launch paths during recognized single-run CLI jobs without interrupting them. Show a version reminder only when the server from the last tool discovery is still running.
- Offer an optional idle Hermes gateway restart. Shared profiles require a separate confirmation. Windows Setup installs new builds in separate folders so active clients can keep using their existing files.
- Migrate standard lowercase Codex registrations to CM1B when automatic connection updates are enabled and Codex has closed. Keep custom rules and permissions for manual review.
- Show pending connection changes in Integrations and Updates. Alert users to unresolved connection issues while the app is open, with a separate notification setting.

## 1.32.1 (2026-12-29)

- Opt in to automatic MCP connection upgrades across desktop clients. Wait for detected clients and gateways to exit, preserve custom Hermes jobs and roll back failed changes.
- Center the desktop window on first launch and keep its position on restore.
- Open the desktop faster by loading diagnostics on demand and preparing Windows runtime modules during packaging.
- Keep Settings together as a single surface when scrolling on Windows. Wait for the first paint on launch and restore. Reuse pending Settings reads when opening the page.
- Register the Windows notification sender as CM1B. Reveal each page after its controls are drawn and keep the connection panel stable when switching clients.
- Count connections that need review in the sidebar. Identify managed Hermes copies that need refreshing even if the desktop app stays in the same folder.
- Preview rejected and archived drafts inline. Keep vault health actions together and fix the focus border on dropdowns.
- Choose pending and maintenance alerts separately, mute them together or send a test notification from Settings.
- Check vault location and directory conflicts before setup or connection changes. Clarify source installation and Codex registration.
- Fix Linux portable updates from earlier CM1B versions. Check each portable archive with the desktop updater before shipping it.
- Wait for the previous desktop app to exit before opening an update. Keep the previous package available for rollback.
- Flag connections that still point to an older package. Review each saved vault and update the path without enabling disabled connections.
- Keep unrelated files during Windows installer upgrades and preserve additional startup preferences.
- Add a desktop walkthrough and four screenshots using a fictional vault to the README.

## 1.32.0 (2026-12-28)

- Review selected pending notes with the configured maintenance model inside Pending Notes. Keep uncertain decisions for manual review.
- Add optional login startup, tray controls and close-to-tray behavior.
- Apply or skip selected suggestions, open the last decision from a draft card and archive or reopen rejected drafts.
- Separate Wiki Gardener priorities, recent changes and backup status. Match connection menus to the desktop theme.
- Update changed embedding entries from Settings and check model compatibility before reusing existing vectors.

### Integration changes from the 1.31.5 candidate

- Enforce review decisions across local automatic connections to the same vault. Block Turkish privacy requests, tentative statements and retractions before queuing or writing.

- Verify the local MCP handshake, ping, version, tool list and access hints from Integrations. Separate configuration, historical client discovery and the local probe.
- Add read-only access and review-first capture. Preserve rejected drafts, flag uncertain statements and refuse unresolved or conflicting project targets.
- Keep recent project facts and captured decisions visible alongside active decisions in compact project briefs. Signal when the brief ran out of space. Opt in per binding to report Markdown file counts without reading document contents.
- Report the CM1B package version and use CM1B for new Codex registrations. Preserve existing names unless the user selects the migration.
- Preserve comments in supported OpenCode and OpenClaw profiles. Respect OpenClaw state paths and the enabled flag.
- Add a reproducible local [integration comparison](docs/integration-benchmarks.md) and isolated profile tests.

## 1.31.0

- **Desktop review** ? Open Wiki Gardener directly from the sidebar. The redesigned Pending Notes cards include a Reject action and an embedded Find Note picker for choosing an existing target.
- **Cross-platform vault paths** ? Canonicalize Windows extended paths and supported macOS system links. Validate the vault root once per read pass to avoid repeating filesystem checks for every note. Writes still validate paths independently.
- **Archive maintenance** ? Check title overlap and shared technical identifiers before creating a second note for a renamed incident.
- **Licenses and attribution** ? Include the Devicon MIT license and clarify the sources of provider icons and the locations of bundled Windows runtime notices.

- **Second Brain Knowledge Curation Lifecycle (Phases 1–4)** (`payload/mcp/knowledge_schema.py`, `payload/mcp/knowledge_router.py`, `payload/mcp/project_bindings.py`, `payload/mcp/vault_ops.py`, `payload/mcp/server.py`, `payload/mcp/live_capture.py`, `cm1b_install/archive_maintenance.py`, `cm1b_install/wiki_gardener.py`, `cm1b_install/project_context.py`, `cm1b_install/desktop/review_panel.py`, `cm1b_install/desktop/settings_panel.py`):
  - **Phase 1 — Knowledge Roles, Typed Relations, Managed Blocks & Semantic Health (`knowledge_schema.py` + `vault_ops.py`):** backward-compatible document role inference (`project`, `area`, `concept`, `decision`, `preference`, `troubleshooting`, `person`, `goal`, `research`, `note`, `capture`, `receipt`, `task-board`, `dashboard`, `log`), strict `external_managed` protection (kanban/task boards such as `Pinlist.md` and `boards/*` are never mutated or chosen as canonical parents by automation), 6 validated typed relation verbs (`part_of`, `applies_to`, `uses`, `fixes`, `supersedes`, `relates_to`) with role compatibility matrix & cycle detection, `<!-- cm1b:relations:start/end -->` and `<!-- cm1b:map:start/end -->` managed blocks preserving user prose verbatim, verbatim evidence quote verification, optional validated `project` and `relations` parameters on `obsidian_save_note` and `obsidian_update_note`, and additive `"curation"` semantic health metrics in `obsidian_vault_health`.
  - **Phase 2 — Prevent New Fragmentation (`knowledge_router.py` + `obsidian_prepare_write` + upgraded `archive_maintenance.py` & `live_capture.py`):** adds read-only `obsidian_prepare_write` MCP tool (0 LLM calls) using CM1B's own retrieval + entity index (including ambiguous stem collisions like `Pinlist.md` vs `Pinlist Projesi.md`), cleanly separating `protected_targets` from writable/parentable candidates with headings, excerpts, and `expected_rev`; replaces `archive_maintenance.py`'s flat catalog with retrieval-driven candidate evidence packs supporting `update`, `create`, `supersede`, `project`, and typed `relations` with `protect_external=True`; adds optional validated `project_ref` on `obsidian_capture` without breaking `_correct()` measurement updates; updates shared MCP/SOUL write instructions concisely.
  - **Phase 3 — Repair Existing Fragmentation (`cm1b_install/wiki_gardener.py` + Wiki Gardener sidebar page):** incremental 4-stage Wiki Gardener (`G0` deterministic inventory, `G1` bounded retrieval topic packets without transitive snowballing, `G2` deterministic or 1-LLM-call-per-packet editorial review across any configured CM1B provider, `G3` strict schema/cycle/external-managed/verbatim-evidence validator + `expected_rev` pinning + permanent rejection memory) saving review-first Garden Plans outside the vault with unified before/after Markdown diffs, preflight-verified grouped apply, and reverse-order grouped rollback (`undo_garden_batch`) via `write_history` — never auto-merging or deleting originals.
  - **Phase 4 — Project Continuity (`payload/mcp/project_bindings.py` + `cm1b_install/project_context.py` + `obsidian_project_context` + Settings UI):** vault-scoped private workspace bindings stored outside the vault and outside project repos (`<CM1B_STATE>/projects/<vault-hash>/bindings.json`) with longest-ancestor and monorepo-safe Git common-dir/worktree resolution (reusing `project_git.py`), read-only compact `obsidian_project_context(workspace="", project="")` MCP tool with bounded JSON envelope, cross-OS `--session-start` orientation CLI, legacy Git project-memory read-only migration preview, deterministic `refresh_project_map` for `<!-- cm1b:map:start/end -->`, and a **Project workspace bindings** card in Desktop Settings.
  - **Hardening, Session-Undo Recovery & Writing Benchmark:** unified final-document graph validation across all writers, unified `effective_status` & supersession conflict visibility (cycles/drafts never hide active decisions), centralized external-document & folder protection, negation/polarity contradiction grounding and cross-project merge isolation in archive maintenance, thread-safe `vault_transaction` + preallocated resumable session-undo recovery with Desktop recovery controls, shared `decide_placement` engine with structured dismissal feedback reasons, review-gated Inbox `promote_note` / `consolidate_note`, Desktop & CLI Semantic Gardener access, 15/9 MCP tool verification, and a 10-scenario deterministic writing quality benchmark (`tests/test_writing_quality_benchmark.py`).
  - **Phase 5 Vault Triage, Guarded Edits, Cross-OS Privacy & Acronym/Lifecycle Routing:** adds read-only `obsidian_vault_triage` (`payload/mcp/vault_triage.py`) with physical rollback recap, local/Drive backup freshness, and deterministic zero-LLM inventory prewarming (`36×` faster triage at 1,000 notes); adds revision-guarded counted replacement (`expected_replacements` + BOM/CRLF + size cap) in `obsidian_replace_text`; adds vault-external surfacing telemetry & direct/session feedback (`project_bindings.py`); fixes POSIX `0o600` private file creation in `move_note`; splits confirmed active (`private-release`, `live`, `shipped`, multilingual equivalents) vs in-flight (`in-progress`, `beta`, `wip`) lifecycle statuses so active projects own decisions without allowing in-flight supersession; adds self-confirmed project/area acronym matching (e.g., `CMI` -> `Customer Migration Intelligence`, `DRL` -> `Deposit Renewal Lab`) with strict ALL-CAPS, symmetric diacritic, collision-review, and workflow-noun specificity guards; achieves **16/16 PASS** (`0` fail, `0` invalid runs) on the independent 6-vault multilingual Writing, Governance & Scale v4 benchmark.

## 1.30.6

- **Write Quality v2.1 Precision & Integrity Hardening** (`payload/mcp/vault_ops.py`, `payload/mcp/live_capture.py`, `payload/mcp/write_history.py`, `cm1b_install/archive_maintenance.py`):
  - **Per-key precision classes & self-vault homonym calibration (`vault_ops.build_entity_index`, `discover_related_notes`):** fixes the false-linking bug where single-word person nicknames or generic aliases (e.g. a person alias `"bood"`, `"hook"`, `"kardeşim"`) inherited `strong` status from another key of the same target note. Every indexed key now carries its own `(origin, class)` (`strong | alias_multi | title_only | never`), person notes auto-match ONLY on multi-word full names from stem/title, single-word plain aliases are `never`, Turkish diacritic homographs (`ask` vs `aşk`) are guarded, and Pass 2 self-vault calibration demotes unlinked homonyms while honoring explicit `cm1b-link-keys:` opt-ins.
  - **Thread-safe frozen entity cache with rename/move/undo invalidation:** replaces count+mtime cache signature with a `blake2b` digest over `(schema, NFC(rel), mtime_ns, size)`, adds per-vault build locking + LRU bounding + `MappingProxyType` freezing, and invalidates immediately on every atomic write, `move_note`, and `write_history.rollback`.
  - **Hardened `verify_and_clean_wikilinks` and `_wikilinks`:** handles code fences BEFORE `%%...%%` and `<!--...-->` comments (preventing `%%time` in code blocks from eating prose links), preserves `[[#Heading]]`/`[[^block]]` anchors, existing non-`.md` attachments (`![[diagram.png]]`, `[[doc.pdf]]`), ambiguous real note links, and Markdown table-escaped `\|` pipes, while unwrapping unresolved or weak-alias links (`[[bood]]`) to plain text.
  - **Hardened `obsidian_update_note` section-merge:** fixes CRLF `\r\r\n` doubling and no-op detection by normalizing to LF before merge and restoring original line endings once; restricts bullet deduplication to top-level bullets outside code fences with an exact-meaning key (preserving `+5%`/`-5%`, `C++`/`C#`, `[ ]`/`[x]`, CJK, and nested child subtrees); avoids inserting inside `<!-- cm1b:...:start/end -->` managed blocks or multi-line `%%...%%` comments; fixes Turkish `İ/I/ı` heading matching (`Ideas`/`ideas`, `API`/`Api`, NFD); preserves `C#`/`F#` headings and rejects multi-line headings; fixes `_duplicate_scan` empty-sequence crash on emoji-only filenames.
  - **Hardened `live_capture` & `archive_maintenance`:** eliminates title-mode bypass in `_resolve_capture_related` (`title_from_body=True`, `persistable`-only, no auto person links in `personal_context`); recomputes `related:` on `_correct()` with strict position/format checks so stale/false links are never preserved; resolves Step 2 canonical matches on **title only** (preventing LLM-generated aliases from false-merging into an unrelated person/project note); stages unverified explicit LLM updates, stale targets, and case-insensitive path collisions; filters and marks auto-created LLM aliases (`cm1b_alias_unverified: true`); wraps `apply_proposal` in `_bind_vault`; uses normalized bullet keys for update dedup; hardens `relink_isolated_notes` to truly isolated notes, clears `cm1b_isolated`, defaults `--relink --apply` to `canonical_parent`-only, adds automatic rejection memory (respecting manual removals and undo permanently), and requires `allow_vault_root=True` for vault-root scans.
- **Cross-OS Installer & Updater Hardening** (`cm1b_install/desktop/updates.py`, `cm1b_install/desktop/updates_panel.py`, `tools/build_unix.py`, `tools/windows_installer.iss`, `.github/workflows/build-bundles.yml`):
  - Resolve symlinks and walk parent directories in `updates.install_kind` (detecting `/opt/cm1b` through `/usr/bin/cm1b`), reject non-dict/spoofed markers across OSes, detect mounted macOS `/Volumes` DMGs (`mounted_dmg`), and display arch-aware `.deb` update guidance at check time as well as prepare time.
  - macOS builds now run `--sandbox-smoke` with `PYTHONDONTWRITEBYTECODE=1` BEFORE stripping xattrs and signing nested Mach-O binaries inside-out (`codesign --verify --deep --strict`), retry `hdiutil create`, and mount + verify + smoke-test the built `.dmg`.
  - Linux `.deb` builds now use universal `-Zxz` compression, normalize `0755`/`0644` permissions independent of umask, omit conflicting portable helper scripts from `/opt/cm1b`, use a valid RFC-5322 `Maintainer` header and `libc6 (>= 2.17)`, and undergo end-to-end CI `apt-get install` -> `cm1b --sandbox-smoke` -> `apt-get remove` verification.
  - Windows CI now verifies both silent `/CURRENTUSER` Inno Setup installation (`PrivilegesRequiredOverridesAllowed=commandline dialog`) and silent uninstall (`unins000.exe /VERYSILENT`) with explicit process timeouts.

## 1.30.5

- **Write Quality v2 & Graph Cohesion Engine** (`payload/mcp/vault_ops.py`, `payload/mcp/live_capture.py`, `cm1b_install/archive_maintenance.py`, `payload/mcp/server.py`, `payload/soul/soul_snippet.md`):
  - **Shared canonical entity index & deterministic link verifier (`vault_ops.build_entity_index`, `discover_related_notes`, `verify_and_clean_wikilinks`):** indexes canonical notes (`wiki/projects`, `concepts`, `decisions`, `people`, `goals`, `entities`) by file stem, frontmatter `title`/`aliases`, H1, and parenthesized acronyms (`(CM1B)` -> `CM1B`) with Turkish apostrophe-suffix folding (`CM1B'nin` -> `cm1b`), `İ/I/ı/i` diacritic normalization, ambiguity fail-closed guards, and hub-frequency IDF damping.
  - **Archive Maintenance v2 ("LLM proposes, deterministic code decides"):** unifies Hermes and all non-Hermes harness writers (`Codex`, `Claude Code`, `Antigravity`, `OpenCode`, `OpenClaw`) onto one deterministic `apply_proposal()` pipeline; injects a compact short-ID canonical vault catalog into the system prompt (keeping user transcript evidence strictly separated); routes canonical updates cleanly into existing notes under `## Updates` / `## Güncellemeler` with conflict/hallucinated-target guards (zero false merges); attaches resolver-verified `parent` and `## Related` links to standalone notes in `Inbox/automatic-notes/` while unwrapping unverified wikilinks (zero broken wikilinks written); adds safe opt-in `--relink` (`--dry-run` default, `--apply` journaled with `expected_rev` + undo).
  - **Smart section-merge in `obsidian_update_note`:** passing an existing single `## heading` now appends cleanly at the end of that section (preserving later sections, ignoring fenced/commented headings, deduplicating repeated bullet lines, returning `section_action` and `deduped_lines`) instead of rejecting with a duplicate-heading error; genuine multi-heading ambiguity still fails closed.
  - **Non-mutating graph-cohesion hints on `obsidian_save_note` & entity-masked duplicate guard:** direct MCP writes preserve user prose verbatim while returning actionable `related_notes`, `canonical_candidates`, `graph_hint`, and `fragmentation_warning` metadata; distinct subtopics of the same project (e.g. `CM1B Benchmark` vs `CM1B Installer`) are no longer false-flagged as title duplicates.
  - **Connected live captures (`payload/mcp/live_capture.py`):** automatically attaches verified `related` frontmatter wikilinks when a captured fact matches an unambiguous canonical vault entity, while preserving strict single-measurement `_correct()` checks, undoability, and byte-identical output when no entity matches.
  - **Upgraded `obsidian_vault_health` & wikilink parser:** strips `%%comments%%`, `~~~` tilde fences, and multi-backtick spans in `_wikilinks()`; keeps `orphans` unchanged while adding `peer_isolated`, `graph_cohesion_pct`, and `fragmented_topics` so index-only islands become visible.
  - **Cross-harness write instructions:** updates MCP server `instructions`, tool docstrings, and `SOUL.md` snippet so all 8 supported clients prefer updating canonical notes and linking standalone notes with verified `[[wikilinks]]`.
- **Cross-OS Native Installers & Updater Guards** (`tools/build_unix.py`, `tools/windows_installer.iss`, `.github/workflows/build-bundles.yml`, `cm1b_install/desktop/updates.py`):
  - Build native installers in CI alongside portable bundles: Windows Inno Setup 6 (`CM1B-Setup-x64.exe`, `AppPublisher=canyrtcn`, user-level install), macOS drag-to-Applications `.dmg` (`CM1B-macOS-arm64.dmg`, `CM1B-macOS-x64.dmg`) with ad-hoc `codesign`, and Linux Debian/Ubuntu `.deb` (`CM1B-Linux-x64.deb`, `/opt/cm1b` + `/usr/bin/cm1b` + Freedesktop `.desktop` entry).
  - Add `install_kind` detection in `updates.py` to handle Inno Setup updates, refuse self-modifying read-only `.deb` (`/opt/cm1b`) installs with clear `apt` instructions, and guard macOS App Translocation launches.

## 1.30.0

- Replace the lexical and hybrid retrieval core with a pure-stdlib, cross-platform multilingual retrieval engine (`payload/mcp/search_engine.py`, integrated in `payload/mcp/vault_ops.py` and `tools/build_supplemental_index.py`):
  - **Incremental BM25F inverted index** over title/aliases/H1, inbound `[[wikilink]]` anchor texts, and note body, combining exact and stemmed term frequencies prior to BM25 saturation.
  - **Multilingual morphology & token fidelity:** Turkish F5 prefix truncation + agglutinative suffix stripping, consonant softening, and diacritic-free matching; isolated English Porter stemming and standard irregular verb/noun lemmatization (never applied to Turkish tokens); CJK overlapping bigrams; hyphenated compound preservation; bilingual EN/TR canonical calendar date tokens (`ym:YYYY-MM`, `ymd:YYYY-MM-DD`); retention of calendar month `May` and meaningful 2-character tokens (`AI`, `UK`, `Go`, `25`).
  - **Pre-stemming O(L) SymSpell delete-1 typo recovery** for zero-DF query terms while strictly skipping digit-containing identifiers, ports, and version numbers.
  - **Multi-granularity passage & graph scoring:** section-window BM25+ with Sequential Dependence Model (SDM) proximity and LogSumExp smooth-max aggregation, coverage-gated atomic paragraph/bullet micro-blocks, rank-1-frozen selective passage RM3 expansion, Diaz (2005) cluster-hypothesis score regularization, and duration-aware slot-preserving supersession permutation for competing dated versions of the same fact slot (immune to dense parametric bias and multi-bullet daily-note noise, disabled on origin-intent or explicit-year queries).
  - **TM2C2 score-normalized hybrid fusion & aligned contextual chunking:** replace 20:1 RRF with Bruch et al. (TOIS 2023) convex score fusion, SNR+coverage query-adaptive alpha, dense spread confidence, LogSumExp chunk pooling, paragraph/heading-aligned `contextual-v2` chunks with character `spans` in `tools/build_supplemental_index.py` (fully backward-compatible with existing indexes and all local/API embedding providers), intra-chunk atomic block lift, Noisy-OR multi-block dilution protection, and cached chunk tokenization + single-pass `evidence` evaluation for low-latency live queries.
- Include `search_engine.py` in `cm1b_install/setup_cli.py`, `distribution/release-files.txt`, and `distribution/manifest.json`, and add multilingual IR unit coverage (`tests/test_search_engine.py`).

## 1.29.0

- Add **Maintenance History** page in the left navigation rail (`cm1b_install/maintenance_history.py` + `cm1b_install/desktop/history_panel.py`):
  - Persist a vault-scoped, bounded run log (`history.jsonl`) recording **every scheduled and manual** archive maintenance run, local vault ZIP backup, and Google Drive backup (plus automatic backfill of existing `last-run.json` receipts).
  - Show status, trigger (`Scheduled` / `Manual`), duration, model/sources/profiles, **exact created, updated, and Pending Notes paths**, unchanged/filtered counts (NOOP, opt-out, secret redactions, rejected proposals), and structured error root causes (including quota/HTTP 429 notices), with kind filters, one-click **Run maintenance now**, and **View report**.
- Overhaul the **Additional embedding model** engine (`payload/mcp/embedding_client.py`, `tools/build_supplemental_index.py`, `cm1b_install/desktop/embedding_panel.py`, `payload/mcp/vault_ops.py`):
  - **Fix critical search integration bug:** managed desktop embedding indexes (`managed_embedding_index`) now power **full RRF hybrid semantic search** directly inside `vault_ops.search()` (including zero-lexical-overlap cross-language and paraphrase queries) instead of being skipped whenever a legacy `.obsidian-semantic-index.json` file was absent.
  - Support both **local servers** (`Ollama`, `Local OpenAI-compatible` such as LM Studio/llama.cpp/vLLM) and **API providers** (`Google AI Studio / Gemini`, `OpenAI`, `OpenRouter`, `Voyage AI`, `Cohere`, `Mistral AI`, and `Custom OpenAI-compatible API`), with live **List models** discovery, query/document task types (`RETRIEVAL_QUERY` / `RETRIEVAL_DOCUMENT`, `input_type`), strict HTTPS enforcement for remote hosts, and private owner-only API key storage (`secret.json` outside the vault, never inside the index or vault).
- Upgrade the **Updates** engine and cross-platform packaging:
  - Support standalone portable release assets across all platforms in `cm1b_install/desktop/updates.py` (`CM1B-Windows-x64.zip`, `CM1B-Linux-x64.tar.gz`, `CM1B-macOS-arm64.zip`, `CM1B-macOS-x64.zip`, with `CM1B-Source.zip` fallback) with safe tar/zip extraction and full Turkish/English localization in `UpdatesPanel`.
  - Add `canyrtcn` publisher metadata to Windows `CM1B.exe` (`AssemblyCompany`, `AssemblyCopyright`), macOS `Info.plist`, Linux desktop launcher (`install-desktop.sh` / `uninstall-desktop.sh`), and a user-level Windows Inno Setup 6 installer script (`tools/windows_installer.iss`, `AppPublisher=canyrtcn`, `--installer` flag in `tools/build_windows.py`).
- Fix brain & desktop edge cases: normalize Windows paths in `vault_ops._link_inventory()` to POSIX forward slashes (`backlinks` and `vault_health`), invalidate `_SCAN_CACHE` immediately on atomic writes, recognize `[kaydetme]` opt-out shorthand in both live capture and archive maintenance, include `embedding_client.py` in `setup_cli.payload_mapping`, and cancel pending background model-catalog poll timers cleanly on window close.
- Add **dynamic multi-source conversation archive maintenance**:
  - Choose any combination of supported AI apps to include in scheduled maintenance directly in **Settings → Maintenance model** (**Conversations included in maintenance** checkboxes for `Hermes`, `OpenClaw`, `Codex`, `Claude Code`, `Antigravity`, and `OpenCode`), complete with live detection & profile-count badges, a plain-language explanation, a one-click **Select detected** button, and empty-selection protection.
  - Persist explicit `source_clients` lists in `archive-model.json` (with full backward compatibility for existing `source_client` configs) and support comma-separated `--source-clients` in `cm1b_install.archive_maintenance`.
  - Scan **all OpenClaw profiles and agents** automatically (`~/.openclaw`, all `~/.openclaw-*` named profiles, `$OPENCLAW_STATE_DIR` / `$OPENCLAW_HOME`, every `agents/*/sessions/*.jsonl`, plus optional read-only `agents/*/agent/openclaw-agent.sqlite`), matching Hermes multi-profile scanning and reporting scanned OpenClaw profile names in the receipt and `last-report.md`.
  - Stream JSONL transcripts in O(1) memory (`_stream_jsonl_conversation`) so very large real-world Codex rollouts (300 MB+) scan cleanly without excessive memory use, and filter harness-injected scaffolding noise across **Codex** (`<environment_context>`, `<permissions instructions>`, `<collaboration_mode>`, `<INSTRUCTIONS>`, `<turn_aborted>`, `# AGENTS.md instructions`), **Claude Code** (`isSidechain`, `isMeta`), **Antigravity** (`<USER_REQUEST>` unwrapping, `<SYSTEM_MESSAGE>`, `<CONTEXT_SUMMARY>`), and CM1B's own extractor prompts.
- Eliminate desktop Settings rendering glitches, blank/ghosted widgets during scrolling, grey sub-frame artifacts, and sluggish or ignored combobox clicks across Windows, Linux, and macOS:
  - Replace unstyled `ttk.Frame` containers inside `MaintenanceModelPanel` with matching card-colored `tk.Frame` panels and set a card-consistent `TFrame` style.
  - Consolidate Settings vault loading into a single concurrent background snapshot (`SettingsPanel.load_all`) with passive model-catalog caching and avoid unnecessary reloads when revisiting Settings for the same vault.
  - Guard all visibility and state updates (`set_visible`, `set_widget_state`) so `render()` never triggers redundant geometry/layout storms, initialize `resize_workspace` from the target window size, and flush `update_idletasks()` before `deiconify()` so the first painted frame opens directly in its final layout without a compact-to-wide flash.
  - Replace `tk.Canvas.create_window`/`yview_scroll` scrolling in `SettingsPanel` with pure cross-platform `place()`-positioned, 60Hz frame-coalesced scrolling (ignoring pure `y`-offset `<Configure>` feedback) to eliminate Win32 `ScrollWindowEx` scroll ghosting and blank static labels across Windows, macOS (`aqua`), and Linux (`x11`).
  - Pre-blend rounded button, combobox, chevron, and panel-corner PNG assets into opaque 24-bit RGB surfaces (`Card.TCombobox`, `CardQuiet.TButton`, `Update.TButton`, `round_panel`) so Tk 8.6 on Windows blits natively without costly per-widget DWM `GetDIBits` alpha readbacks (2–3x faster tab switches and smooth scrolling without blank white buttons).
  - Override `clam` theme's `{readonly focus -> white}` and `{!focus -> white}` combobox text maps so clicking and closing any dropdown never turns its selected text invisible, keep `source_fields` visible (disabled) during initial Settings load to avoid a vertical layout jump, unbind accidental closed-combobox wheel mutations, pad combobox dropdown arrow hit targets cleanly without image tiling (`sticky=""`), prevent `<FocusIn>` auto-scroll from jumping comboboxes during mouse clicks, and launch Windows scheduler subprocesses with `CREATE_NO_WINDOW` so background status checks never flash consoles or steal focus.
- Add configurable archive **Lookback window** (`window_days`: `7`, `14`, `30`, `60`, `90`, `180`, `365` days, custom day count, or `All history` / `0`) in **Settings → Maintenance model**, persisted per vault in `archive-model.json` and honored by `archive_schedule` and `archive_maintenance`.
- Fix `window_days=0` ("All history") cutoff handling in dry-run and non-Hermes session discovery, and track per-line watermarks (`last_line`) in non-Hermes JSONL cursors so expanding the lookback window or appending new messages never reprocesses already-processed turns or sessions.
- Host the bundled Windows Python runtime (`python3*.dll` via PEP-384 `Py_Main`) directly inside `CM1B.exe` with `SetCurrentProcessExplicitAppUserModelID` and `PER_MONITOR_AWARE_V2` DPI awareness so CM1B appears directly as **Cross Memory One Brain** (with the CM1B icon, not under `Python`) in Windows Task Manager and Taskbar, while preserving `sys.executable` pointing to `runtime/python.exe` for MCP servers and scheduled tasks; also pass `className="CM1B"` on Linux.
- Fix **OpenCode** archive maintenance (supporting both modern `opencode.db` SQLite and legacy `storage/message` + `storage/part` JSON with watermark cursors), guard all clients against re-ingesting CM1B's own extractor prompts, default `Conversation source` to **All detected clients** when Hermes is not installed, generate a unified language-aware Markdown report (`last-report.md`) for both Hermes and non-Hermes users (accessible via **View report** in Settings alongside run counts), and quietly pre-warm Settings status in the background so opening Settings feels instant.
- Harden **Google Drive backup** (`drive_maintenance` + `vault_drive_backup`): automatically extract folder IDs from pasted Drive folder URLs, prevent duplicate Drive uploads when running **Back up to Drive now** repeatedly, detect accidentally chosen OAuth client-secret files vs authorized token JSON files, persist refreshed OAuth tokens atomically, and validate `Keep copies` bounds consistently.

## 1.28.0

- Separate **Local vault backup** (`cm1b-vault-*`), **Google Drive cloud backup** (`cm1b-drive-*`), and **Conversation archive maintenance** (`cm1b-archive-*`) into independent schedules with configurable frequencies (**Daily**, **Twice daily**, **Weekly**, **Monthly**) across Windows Task Scheduler, macOS `launchd`, Linux `systemd`, the Desktop Settings UI, and terminal/agent CLIs (`cm1b_install.maintenance`, `cm1b_install.drive_maintenance`, `cm1b_install.archive_schedule`).
- Add **Google Drive backup** configuration, cadence scheduling, and one-click **Back up to Drive now** directly in **Settings → Google Drive backup**, alongside terminal/agent CLI commands (`config`, `set`, `status`, `run-now`, `remove`).
- Add **OpenClaw** support across Desktop **Integrations** (`~/.openclaw/openclaw.json`, `mcp.servers.cm1b`), managed live-capture instructions (`AGENTS.md`), conversation archive scanning (`~/.openclaw/agents/*/sessions/*.jsonl`), client icon assets, and the updated Supported Platforms banner (`docs/assets/platform-support.png`).
- Add a portable, zero-seal CM1B conversation archive maintenance engine (`cm1b_install.archive_maintenance`) with **Conversation source** selection (`Hermes`, `Codex`, `Claude Code`, `Antigravity`, `OpenCode`, `OpenClaw`, or `All detected clients`), opening **Settings → Maintenance model** to every CM1B user across Antigravity CLI (`agy`), Codex CLI, OpenCode CLI, Ollama, OpenCode Go API, and OpenAI-compatible APIs without `unsupported` lockouts or fragile host/config/SOUL byte seals.
- Scan **all** Hermes profiles (`default` + `profiles/*` with a `state.db`) automatically when Hermes is selected, deliver reports to the chosen **Maintenance report profile** (`bot-chat:<profile>`), skip `[Cronjob "` / `Cronjob Response:` echoes, filter verbose tool blobs and cap oversized prompt payloads to avoid accidental tool calls and quota spikes, surface HTTP 429 / quota exhaustion cleanly via `QuotaExhaustedError` without advancing unprocessed cursors, and retry once if an agentic CLI attempts a disabled tool call.
- Implement isolated, tool-free `agy` CLI `stream-json` execution in `cm1b_install.maintenance_providers.text_reply` with Windows-safe temporary directory cleanup (`ignore_cleanup_errors=True`) and built-in deterministic secret redaction, TR/EN explicit opt-out (`SOURCE_OPTED_OUT`), and practical schema/echo/grounding checks.

## 1.27.6

- Name undated-path `Inbox/` captures (`obsidian_save_note` without `path` and `obsidian_capture` without `live_type`) with readable, word-boundary titles preserving spaces and Unicode characters instead of lowercase hyphenated slugs, and strip redundant capture-date prefixes or suffixes so dates are not repeated in filenames.
- Update the LoCoMo retrieval benchmark chart in `README.md` and `docs/benchmarks.md` from the v1.27.5 local evaluation run (1,533 questions, identical retrieval scores and rankings).

## 1.27.5

- Automatically manage a short, marker-bounded English live-capture instruction block in each client's local instruction file (`AGENTS.md` for Codex, OpenCode, and DeepSeek Harness; `CLAUDE.md` for Claude Code; `SOUL.md` for Hermes; `GEMINI.md` for Antigravity) whenever chat capture is enabled or changed through Integrations. Switching to Manual, switching vaults without capture, or disabling the connection removes only the managed block while backing up and preserving existing user instructions.

## 1.27.4

- Name new live-capture notes under `Inbox/live-captures/` with a readable word-boundary title and a short 12-character digest suffix instead of a raw 64-character hex hash, and keep frontmatter titles on clean word boundaries. Preserve deduplication and measurement corrections for existing full-hash notes.
- Keep `obsidian_capture` in `tools.tool_search.keep` when enabling chat capture on a Hermes profile that already uses selective Tool Search loading.
- Normalize Windows `\\?\` drive prefixes returned transiently during concurrent vault path resolution.

## 1.27.3

- Show counts for archive items waiting for content or source verification in Pending Notes. The counts come from the selected vault's last completed maintenance run.

## 1.27.2

- View and edit the selected vault's archive inference settings from Settings.
- Refresh available models, select a supported reasoning effort and configure optional model APIs for compatible archive workers.
- Add portable Linux x64 and macOS Apple Silicon and Intel desktop downloads.
- Search existing note destinations by title and folder and preview the complete resulting Markdown before approval.
- Include the OpenCode and DeepSeek Harness icons in Integrations.

## 1.27.1

- Select a model, provider and reasoning effort for a new Hermes conversation archive job. Verify the saved settings and preserve existing scheduled jobs.
- Explain how to select or change the maintenance model from Hermes and how local backups differ from AI maintenance.

## 1.27.0

- Choose automatic, decisions and projects only, or manual capture per desktop connection. A vault switch requires its own choice.
- Keep ambiguous matches in Pending Notes with suggested destinations. Inspect the last non-private capture outcome without storing chat text in the status record.
- Apply a confirmed measurement correction only to the identified, unchanged live capture with a matching revision and undo history.
- Add opt-in project reminders and local draft checkpoints for Claude Code and Codex.
- Support a verified comparison provider for guarded archives without changing the approval writer.

## 1.26.0

- Verify repeated live captures after concurrent writers finish and handle brief Windows sharing conflicts without replaying writes.
- Browse eligible existing notes even without archive suggestions. Review an editable destination before approving a draft.
- Connect OpenCode v2 and DeepSeek Harness from Integrations with opt-in live capture.
- Preview or create project-specific agent guidance without overwriting existing instructions.

## 1.25.1

- Use accelerated vector comparison when the Python runtime supports it.
- Improve passage selection during hybrid search while keeping the two leading results and the original source pool.
- Keep opt-in conversation captures separate from the shared maintenance catalog and activity log. Preserve validation, duplicate detection and undo.
- Scope the local capture preference to the current user, server and vault. Explicit connection settings take priority.
- Respect opt-outs and uncertain statements in live capture. Keep separate confirmed topics distinct.
- Refresh Pending Notes when an earlier background check finishes after the screen opens.
- Show when Pending Notes has no drafts available after a successful archive check.
- Refresh the LoCoMo and LongMemEval-S scorecards and document how each sample was evaluated.

## 1.24.1

- Show the LoCoMo and LongMemEval-S rankings in the README and keep the benchmark page focused on those two results.
- Isolate archive review test fixtures from the periodic desktop refresh so the same preview and approval checks run reliably.

## 1.24.0

- Add a vault-scoped local embedding model from Settings. Test the server, build the index in the background, and turn the model off from the same screen.
- Open Integrations on the first launch and restore the last screen after a normal close.
- Update the ranked LoCoMo and LongMemEval-S scorecards with the tested model and question scope.

- Rank verified hybrid matches using locally supported passages and agreement between keyword and semantic results. Keep the candidate set, the existing answer-source plan, and lifecycle checks.
- Reuse equivalent search normalization for ASCII text and avoid copying note suffixes during term counting.

## 1.20.0

- Refresh the four release scorecards with rerun retrieval and answer results and label the optional local embedding configuration.
- Add English and Turkish desktop settings and opt-in checks for stable GitHub releases. Verify the download and open the updated app from a separate folder so the existing installation remains available.
- Load pending-note status promptly. Verify draft text in the background, show the destination and exact change, and bind each approval to that verified preview.
- Save eligible, user-confirmed decisions, work preferences, and project facts directly when live capture is enabled. In Hermes maintenance, save confirmed facts with a safe destination and queue cases that need a destination or revision decision.
- Add focused source excerpts and an optional local supplemental index to search. Keep the existing leading results and protect current-source queries.

- Open the Windows x64 desktop package with `CM1B.exe` using the included Python runtime and locked dependencies.
- Review pending notes and manage client integrations in the same desktop app. Review, approve, and save drafts as separate steps, with a terminal review menu and verified draft backups.
- Add passage matches to longer default keyword searches. Keep the first five results and preserve exact identifier, scope, and freshness handling.

## 1.7.0

- Use complementary passages alongside ranked notes in longer searches. Keep the leading relevance results and add supporting passages to the evidence returned to the client.
- Validate note and semantic index contents before using their status, freshness, or embeddings. Read current file bytes during duplicate-write checks.
- Update the retrieval scorecard with paired LoCoMo and Memora results, including the measured trade-offs.

## 1.6.0

- Schedule a verified local backup from the desktop app or setup. View the daily schedule and the last run independently of the MCP client.
- Set a local start time for a new Hermes archive job. Installed jobs retain their schedules.
- Enable opt-in in-turn capture or a read-only MCP connection without changing the default tool set.
- Bind a Git checkout to a vault and share verified checkpoints across linked worktrees and clients. Generate a project-specific startup hook for Codex or Claude Code.
- Limit keyword and semantic search to a selected vault-relative folder.
- Update an existing desktop connection in place. Preserve its vault and enabled state, and back up and verify managed Hermes files.
- Recover a multi-file undo after a transient I/O failure without discarding the operation's journal.

## 1.5.0

- Adopt same-vault Hermes connections created by the desktop app when installing the managed profile. Keep the managed server when editing its desktop connection.
- Install into empty and flow-style Hermes YAML configurations, and keep managed Hermes profiles paired with their backup vault.
- Verify the saved interpreter and server before writing client settings when enabling a connection.
- Recognize Antigravity's global MCP settings even when an older IDE configuration exists.
- Keep transient Windows Hermes cleanup from invalidating scheduler capability checks, and identify missing scheduler options.
- Report window initialization failures and verify Tk can open a window before launching the Windows app in the background.
- Document source installation with locked dependencies on Intel macOS and exercise it on a native runner.
- Compare the full MCP tool lists reported by the clients with the tools exposed by their registered launchers.

## 1.4.0

- Coordinate writes, undo, and backups across CM1B profiles that share a local vault. Update and restart all participating clients and backup runners. Existing undo records remain usable from their original profile.
- Add the optional `evidence` argument to `obsidian_search` for questions that span several sources. It combines keyword and semantic results when a semantic index and provider are available.
- Allow pending Windows file deletions to finish before removing empty directories created by a failed installation.

## 1.3.2

- Refresh the local semantic index only after its contents are parsed and its file identity is verified. Failed refreshes fall back to keyword search until the index becomes readable again.

## 1.3.1

- Grouped the installer code and desktop assets under `cm1b_install/` and the release metadata under `distribution/`. Run the launchers and setup commands from the project root.
- Reduced repeated filesystem checks during search while keeping note replacements, new files and removed files visible to other clients. Exact compound identifiers keep priority over partial matches.
- Blocked confirmed duplicate note bodies across titles. Similar titles, aliases and templates produce a review warning, so distinct records can be filed without overriding the guard.

## 1.3.0

- Added a desktop integration manager that finds supported apps, connects them to an Obsidian vault, and lets users switch, disable, or restore connections. It includes an isolated sandbox and a GitHub profile link.
- Added an optional Windows download with the `CM1B.cmd` launcher and locked Python dependencies.
- Restricted local backup directories and ZIPs to their owner on Linux and macOS. Drive uploads are checked before sending data, and failed new uploads are permanently deleted when Drive confirms the request.
- Added opt-in direct loading of the core CM1B tools in Hermes builds with Tool Search `keep` support, plus a profile-wide mode for older builds.
- Added a brain-shaped Obsidian graph with fictional notes to the README.
- Organized user guides, tests and release tools into dedicated folders and removed unused branding files.
- Added a copyable installation prompt and an agent guide for the existing quick-start flow and stdio MCP clients.
- Added a desktop demo that runs quick start and a two-process MCP note handoff in a fresh temporary workspace.
- Added a quick-start prototype that verifies setup before displaying MCP client settings, with an explicit Hermes profile option.
- Added CM1B artwork, compatibility badges, and a platform and client setup guide to the README.
- Added shell-independent setup and MCP configuration output, a standalone stdio verification mode, and Windows, Linux and macOS CI jobs.
- Centralized profile paths and cross-process locks. Added JSON argv support for post-write hooks.
- Switched public documentation, CLI messages and new maintenance prompts to English. Existing recognized Hermes cron jobs keep their original names and schedules.

## 1.2.1

- Scoped local backup comparison, verification and retention to each vault. Drive duplicate detection and retention use the same vault identity.
- Added Hermes installation preflight and rollback if cron registration or installation verification fails.
- Added `--upgrade` to back up and refresh installer-managed files while retaining compatible MCP settings and cron jobs.
- Used a rolling 14-day window for new maintenance jobs and recognized v11 and v12 prompts.
- Added a release allowlist, SHA-256 manifest, upgrade guidance and local release checks.

## 1.2.0

- Added MCP search, reads, revision-checked writes and operation undo for a shared Obsidian vault.
- Adapted the MCP and vault engine from the MIT-licensed upstream revision `f79c64f`. Added the Hermes installer, maintenance workflow, backup scripts and operation history.
