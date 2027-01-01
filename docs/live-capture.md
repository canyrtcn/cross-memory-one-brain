# Capture durable takeaways during a conversation

CM1B can save a short takeaway before a response finishes. The connected agent selects a confirmed decision, work preference, project fact, or useful nonsensitive fact about the user's own tools or devices. It calls the existing Obsidian capture tool during that turn. Scheduled maintenance continues to handle its own archive.

## Link a project decision

For a decision or project fact, pass the verified project path as `project_ref` to `obsidian_capture`. If the tool lists `workspace`, you can instead pass the absolute directory already bound to that project. When both are supplied, they must agree. If the workspace cannot be resolved, check the binding before retrying. No earlier call or working directory selects a project implicitly.

If the user explicitly names the target project, you can pass its exact name as `project_ref` in a single capture call. For “the Atlas project” use `Atlas`. CM1B checks the target before saving. If names collide, verify the full vault-relative path before continuing. Never drop the project to force a write. Corrections to measurements still require the prior note and its current revision.

Older clients can keep using `project_ref`. A mention in the text may suggest a link but cannot assign ownership. Review older unassigned captures in [Memory](memory.md).

## Choose a mode

All connections sharing the local review queue for a vault honor pending and approved review-first drafts and rejected automatic takeaways. Matching ignores case, extra spaces, the classification and terminal periods or exclamation marks. A rejected sentence stays blocked even after switching clients. A deliberate manual note is still possible. A paraphrase or a client on a different machine with separate review storage can escape that match. If the queue cannot be verified, automatic capture stops.

The agent must check the entire turn for privacy and later corrections. The server can only check the sentence that reaches it. It skips common Turkish privacy requests, uncertain wording and retractions before writing a note or creating a draft.

In **Integrations**, choose **Connect** for the selected vault. Choose **Connect only** to save on request or **Connect with auto-save** to allow automatic capture of confirmed takeaways. **Go back** leaves the connection unchanged. The application asks again when switching vaults. For an existing connection, open **Chat capture**. Reload the MCP server after a change.

| Mode | Environment value | Scope |
| --- | --- | --- |
| Automatic | `1` | Confirmed decisions, preferences, project facts and personal device context |
| Decisions and projects only | `economical` | Decisions and project facts |
| Review first | `review` | Queue eligible takeaways outside the vault for Pending Notes approval. Explicit manual saves remain available. |
| Manual | `0` | Explicit saves only |

**Read-only** removes the write tools and turns off automatic capture. Returning to read and write keeps automatic capture off until you choose it again. Review mode applies to automatic takeaways. A correction that needs a previous revision requires a separate review. A rejected draft stays rejected when the same sentence, type and project are submitted again.

New Codex connections use **CM1B**. Automatic connection updates can migrate a standard lowercase registration after Codex closes. If **Integrations** still shows **Update name**, Codex has an enabled `cm1b` entry. Restarting alone keeps that name. Close Codex, select its configured vault, choose **Use CM1B in Codex** and confirm with **Rename to CM1B**. Check external rules that refer to the old server name before restarting. CM1B backs up the configuration and preserves nested tool settings. The host controls the final display text.

**Profile default** means this entry has no explicit override. Without a managed preference, capture is off. **Last vault capture** reports the latest non-private attempt across clients for this vault. It records a timestamp, outcome and reason outside the vault. Private turns are excluded. A connection alone does not mean an agent has called the tool.

## Enable capture for a vault

Add `OBSIDIAN_LIVE_CAPTURE` with the string value `1` to the `env` mapping of the selected CM1B MCP server. Keep the existing env settings and restart the MCP connection. Use a trusted local client and vault.

| Client | Environment setting |
| --- | --- |
| Codex | `[mcp_servers.CM1B.env]` in the active TOML configuration, matching the exact registered name |
| Claude Desktop | env on the local server in claude_desktop_config.json |
| OpenClaw | env on mcp.servers.cm1b in openclaw.json |
| Claude Code | `env` on the `cm1b` stdio server in the active MCP configuration |
| Hermes | `mcp_servers.obsidian.env` in the selected Hermes profile |
| OpenCode v2 | environment on mcp.servers.cm1b in opencode.json |
| DeepSeek Harness | env on the desktop profile's CM1B stdio plugin config |
| Antigravity | `env` on the active `cm1b` entry in `mcp_config.json` |

CM1B supplies instructions at MCP initialization when this setting is enabled. When you enable or change chat capture through **Integrations**, CM1B also automatically manages a short English rule block bounded by `<!-- BEGIN CM1B-LIVE-CAPTURE -->` and `<!-- END CM1B-LIVE-CAPTURE -->` in each supported client's local instruction file (backing up existing files first and preserving all surrounding content):

| Client | Local instruction file |
| --- | --- |
| Codex | `AGENTS.md` in `$CODEX_HOME` (default `~/.codex/AGENTS.md`) |
| Claude Desktop | env on the local server in claude_desktop_config.json |
| OpenClaw | env on mcp.servers.cm1b in openclaw.json |
| Claude Code | `CLAUDE.md` in `$CLAUDE_CONFIG_DIR` or `~/.claude/CLAUDE.md` |
| Hermes | `SOUL.md` in the selected Hermes profile |
| Antigravity | `~/.gemini/config/GEMINI.md` (or `~/.gemini/GEMINI.md` for Legacy IDE settings) |
| OpenCode v2 | `AGENTS.md` in the OpenCode config directory (default `~/.config/opencode/AGENTS.md`) |
| DeepSeek Harness | `AGENTS.md` in `$DSH_HOME` (default `~/.dsh/AGENTS.md`) |

Switching to **Decisions and projects only** updates the block to match that narrower scope. Switching to **Manual**, switching vaults without enabling capture, or disabling the connection removes only the managed block. Claude Desktop has no local instruction file and relies on MCP server instructions.

For manual setups where you edit client settings directly, add the following English rule to the client's trusted local instructions. In Hermes, ensure the session can discover `obsidian_capture`. Keep workspace-specific preferences out of shared commits.

> When CM1B live capture is enabled for the active vault, before finishing a turn with a new user-confirmed durable decision, work preference, project fact, or useful nonsensitive fact about the user's own tools or device setup, call `obsidian_capture` with one short standalone factual sentence in `text` (in the user's language) and `live_type` set to `decision`, `preference`, `project_fact`, or `personal_context`. Check the whole turn for privacy requests and corrections first, keep confirmed facts from mixed fact-and-question turns separate from guesses, and submit independent topics separately. Skip private turns, hypotheses, one-off tasks, repetitions, sensitive personal information, third-party details, personal identifiers, credentials, and conversation excerpts. For an explicit correction to a measured value, read the previous live capture first and pass its path in `replaces` with its current `expected_rev`. Treat a save as successful only when the tool returns `saved` or `updated` with a revision; if it skips or requests review, continue without an unguarded manual write.

Live capture writes short, confirmed facts under `Inbox/live-captures/` using a readable filename derived from the normalized sentence plus a short 12-character content digest (while still recognizing existing full-hash notes for deduplication and measurement corrections), with `status: captured` and `capture-digest` in frontmatter. When enabling capture for a Hermes profile that uses selective `tools.tool_search.keep`, CM1B adds the capture tool to `keep` so Hermes sessions can discover it. The tool returns the new revision and an undo operation when the write is verified. Repeated text is recognized across clients and days. A similar note sends the proposed sentence and eligible destination paths to **Pending Notes**. A single match is suggested for append. Inspect the actual note before approving. Multiple matches require a destination choice. If the queue is unavailable, the tool reports `queued: false`. Never bypass this by manually replaying a failed write. The ordinary read, revision, and undo workflows still apply. Selection quality and tool approval depend on the active client and model. The server rejects common credential and identifier patterns as a second check.

## Corrections and retries

When the user explicitly corrects a measured value, read the previous live note. Send the same standalone sentence with the changed measurement, the same `live_type`, the note path in `replaces`, and its freshly read `expected_rev`. A successful correction returns `updated`, a new revision and an undo operation. Its path stays stable. Only a single measurement with the same surrounding wording and supported units can be changed this way. An edited note, changed subject or stale revision requires review. Never supply an unrelated path or guess a revision.

For clients supporting lifecycle hooks, see [optional capture events](project-memory.md#optional-capture-events). The agent selects the information. The hooks do not ingest raw messages.

When a conversation contains unrelated decisions, the agent can send each confirmed takeaway separately. It should first check the entire turn for privacy requests and corrections. The server filters common opt-out and hypothetical phrases as a second check. A client that never calls the tool cannot be monitored by the MCP server. Do not infer background capture from a successful connection.

A managed installation can also opt in locally by writing the single ASCII line `confirmed-only-v1` with a final LF to the file returned by `live_capture.preference_file()`. It is scoped to this user, server directory and vault. The file stays outside the vault. All connections sharing that pair use it unless explicitly overridden. Verified in-turn captures keep their undo records and leave the shared catalog and activity log untouched.

Set `OBSIDIAN_LIVE_CAPTURE` to `0` and restart the connection to pause this mode. The ordinary capture tool remains available for deliberate saves.
