# Capture durable takeaways during a conversation

CM1B can save a short takeaway before a response finishes. The connected agent selects a confirmed decision, work preference, project fact, or useful nonsensitive fact about the user's own tools or devices. It calls the existing Obsidian capture tool during that turn. Scheduled maintenance continues to handle its own archive.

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

Live capture writes short, confirmed facts under `Inbox/live-captures/` with `status: captured`. The tool returns the new revision and an undo operation when the write is verified. Repeated text is recognized across clients and days. Similar existing notes are surfaced for review. The ordinary read, revision, and undo workflows still apply. Selection quality and tool approval depend on the active client and model. The server rejects common credential and identifier patterns as a second check.

When a conversation contains unrelated decisions, the agent can send each confirmed takeaway separately. It should first check the entire turn for privacy requests and corrections. The server filters common opt-out and hypothetical phrases as a second check. A client that never calls the tool cannot be monitored by the MCP server. Do not infer background capture from a successful connection.

A managed installation can also opt in locally by writing the single ASCII line `confirmed-only-v1` with a final LF to the file returned by `live_capture.preference_file()`. It is scoped to this user, server directory and vault. The file stays outside the vault. All connections sharing that pair use it unless explicitly overridden. Verified in-turn captures keep their undo records and leave the shared catalog and activity log untouched.

Set `OBSIDIAN_LIVE_CAPTURE` to `0` and restart the connection to pause this mode. The ordinary capture tool remains available for deliberate saves.
