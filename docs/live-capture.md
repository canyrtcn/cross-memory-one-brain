# Capture durable takeaways during a conversation

CM1B can save a short takeaway before a response finishes. The connected agent selects a confirmed decision, work preference, project fact, or useful nonsensitive fact about the user's own tools or devices. It calls the existing Obsidian capture tool during that turn. Scheduled maintenance continues to handle its own archive.

## Choose a mode

Install a connection in **Integrations** and answer the one-time question for the selected vault. Choose Yes for automatic capture or No for manual tools. Cancel leaves the connection unchanged. The application asks again when switching vaults. For an existing connection, open **Chat capture**. Reload the MCP server after a change.

| Mode | Environment value | Scope |
| --- | --- | --- |
| Automatic | `1` | Confirmed decisions, preferences, project facts and personal device context |
| Decisions and projects only | `economical` | Decisions and project facts |
| Manual | `0` | Explicit saves only |

**Profile default** means this entry has no explicit override. Without a managed preference, capture is off. **Last vault capture** reports the latest non-private attempt across clients for this vault. It records a timestamp, outcome and reason outside the vault. Private turns are excluded. A connection alone does not mean an agent has called the tool.

## Enable capture for a vault

Add `OBSIDIAN_LIVE_CAPTURE` with the string value `1` to the `env` mapping of the selected CM1B MCP server. Keep the existing env settings and restart the MCP connection. Use a trusted local client and vault.

| Client | Environment setting |
| --- | --- |
| Codex | `[mcp_servers.cm1b.env]` in the active TOML configuration |
| Claude Code | `env` on the `cm1b` stdio server in the active MCP configuration |
| Hermes | `mcp_servers.obsidian.env` in the selected Hermes profile |
| OpenCode v2 | environment on mcp.servers.cm1b in opencode.json |
| DeepSeek Harness | env on the desktop profile's CM1B stdio plugin config |
| Antigravity | `env` on the active `cm1b` entry in `mcp_config.json` |

CM1B supplies instructions at MCP initialization when this setting is enabled. If a client does not pass server instructions to its model, add the following rule to its trusted local instructions. Use `AGENTS.md` for Codex, `CLAUDE.md` for Claude Code, `SOUL.md` for Hermes, or a workspace rule for Antigravity. In Hermes, ensure the session can discover `obsidian_capture`. Keep workspace-specific preferences out of shared commits.

> Before finishing a turn, save a confirmed, useful fact only when the user selected this vault for live capture. Call `obsidian_capture` on that connection with one short factual sentence in `text`. Choose `decision`, `preference`, `project_fact`, or `personal_context` for `live_type`. Keep confirmed facts from mixed fact-and-question turns separate from guesses. Skip sensitive information, third-party details, credentials, and conversation excerpts. Honor requests to keep a turn private. Treat a save as successful when the tool returns `saved` with a revision. If the tool skips or requests review, continue without a manual write.

Live capture writes short, confirmed facts under `Inbox/live-captures/` using a readable filename derived from the normalized sentence plus a short 12-character content digest (while still recognizing existing full-hash notes for deduplication and measurement corrections), with `status: captured` and `capture-digest` in frontmatter. When enabling capture for a Hermes profile that uses selective `tools.tool_search.keep`, CM1B adds the capture tool to `keep` so Hermes sessions can discover it. The tool returns the new revision and an undo operation when the write is verified. Repeated text is recognized across clients and days. A similar note sends the proposed sentence and eligible destination paths to **Pending Notes**. A single match is suggested for append. Inspect the actual note before approving. Multiple matches require a destination choice. If the queue is unavailable, the tool reports `queued: false`. Never bypass this by manually replaying a failed write. The ordinary read, revision, and undo workflows still apply. Selection quality and tool approval depend on the active client and model. The server rejects common credential and identifier patterns as a second check.

## Corrections and retries

When the user explicitly corrects a measured value, read the previous live note. Send the same standalone sentence with the changed measurement, the same `live_type`, the note path in `replaces`, and its freshly read `expected_rev`. A successful correction returns `updated`, a new revision and an undo operation. Its path stays stable. Only a single measurement with the same surrounding wording and supported units can be changed this way. An edited note, changed subject or stale revision requires review. Never supply an unrelated path or guess a revision.

For clients supporting lifecycle hooks, see [optional capture events](project-memory.md#optional-capture-events). The agent selects the information. The hooks do not ingest raw messages.

When a conversation contains unrelated decisions, the agent can send each confirmed takeaway separately. It should first check the entire turn for privacy requests and corrections. The server filters common opt-out and hypothetical phrases as a second check. A client that never calls the tool cannot be monitored by the MCP server. Do not infer background capture from a successful connection.

A managed installation can also opt in locally by writing the single ASCII line `confirmed-only-v1` with a final LF to the file returned by `live_capture.preference_file()`. It is scoped to this user, server directory and vault. The file stays outside the vault. All connections sharing that pair use it unless explicitly overridden. Verified in-turn captures keep their undo records and leave the shared catalog and activity log untouched.

Set `OBSIDIAN_LIVE_CAPTURE` to `0` and restart the connection to pause this mode. The ordinary capture tool remains available for deliberate saves.
