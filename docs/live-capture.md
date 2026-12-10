# Capture durable takeaways during a conversation

CM1B can save a short takeaway before a response finishes. The connected agent decides whether the user confirmed a durable decision, work preference, or project fact. It calls the existing Obsidian capture tool during that turn. Scheduled maintenance continues to handle its own archive.

## Enable capture for a vault

Add `OBSIDIAN_LIVE_CAPTURE` with the string value `1` to the `env` mapping of the selected CM1B MCP server. Keep the existing env settings and restart the MCP connection. Use a trusted local client and vault.

| Client | Environment setting |
| --- | --- |
| Codex | `[mcp_servers.cm1b.env]` in the active TOML configuration |
| Claude Code | `env` on the `cm1b` stdio server in the active MCP configuration |
| Hermes | `mcp_servers.obsidian.env` in the selected Hermes profile |
| Antigravity | `env` on the active `cm1b` entry in `mcp_config.json` |

CM1B supplies instructions at MCP initialization when this setting is enabled. If a client does not pass server instructions to its model, add the following rule to its trusted local instructions. Use `AGENTS.md` for Codex, `CLAUDE.md` for Claude Code, `SOUL.md` for Hermes, or a workspace rule for Antigravity. In Hermes, ensure the session can discover `obsidian_capture`. Keep workspace-specific preferences out of shared commits.

> Before finishing a turn, save one new, durable decision, work preference, or project fact only if the user confirmed it and selected this vault for live capture. Call `obsidian_capture` on that connection with a short factual sentence in `text` and `live_type` set to `decision`, `preference`, or `project_fact`. Skip transient requests, guesses, private information, credentials, and conversation excerpts. Honor requests to keep a turn private. Treat a save as successful only when the tool returns `saved` with a revision. If the tool skips or requests review, continue without a manual write.

Live capture writes short, confirmed facts under `Inbox/live-captures/` with `status: captured`. The tool returns the new revision and an undo operation when the write is verified. Repeated text is recognized across clients and days. Similar existing notes are surfaced for review. The ordinary read, revision, and undo workflows still apply. Selection quality and tool approval depend on the active client and model. The server rejects common credential and identifier patterns as a second check.

Remove `OBSIDIAN_LIVE_CAPTURE` or set it to `0` and restart the connection to pause this mode. The ordinary capture tool remains available for deliberate saves.
