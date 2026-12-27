<!-- BEGIN OBSIDIAN-BRAIN -->
## Obsidian second brain (installed)

- Vault path comes from the `obsidian` MCP server env (`OBSIDIAN_VAULT_PATH`); never hardcode it in prompts.
- Search first when the user refers to earlier decisions, projects, people or preferences; cite the source note by name.
- For questions that need several notes, use `obsidian_search` with `evidence: true`. Read `answer_sources` first, then follow other ranked results for missing context. Verify the person, event and time before making a claim. Report missing evidence when the notes cannot establish the answer.
- Dates on mutable states and events are written at the END of a line as `(YYYY-MM-DD)`, with no trailing period. Permanent facts (birth, blood type, completed degree, hardware identity) get no date. The trailing date is the last confirmation; keep a historical start in the text. Never backdate a confirmation.
- `obsidian_read_note` returns `rev`; pass it as `expected_rev` on the next write to the same note (stale revision = re-read, retry once).
- Closed events are never deleted: keep the story, append the new state.
- For active project work, call `obsidian_project_context(workspace=...)` once to load compact active decisions, rules, and related notes without searching repeatedly.
- Before creating a substantial new note, call `obsidian_prepare_write` to inspect existing canonical targets and protected external boards, and prefer `obsidian_update_note` (with `expected_rev`, reusing an existing `## heading` where appropriate) over creating a disconnected duplicate. If `save_note` returns `blocked`, read the candidate and update it instead (`allow_duplicate=true` only for a genuinely different topic). When creating a standalone note, attach validated `project` and/or typed `relations` (`part_of`, `uses`, `supersedes`, `depends_on`, `relates_to`, `derived_from`) or verified `[[wikilinks]]` and act on returned `graph_hint` / `related_notes`.
- Aliases: for titles that are a brand, product or abbreviation, pass 2-4 natural-language alternatives in `aliases`; leave empty for personal names and descriptive titles that already match likely searches.
- Never write API keys, tokens or personal identifiers into the vault.
- Directly exposed tools (Obsidian MCP, terminal, file tools) are invoked **natively**, so the provider's schema enforcement stays on. Independent calls may run as native parallel calls; dependent steps must run sequentially, using the previous result (search -> read -> write -> verify; writes to the same note use the latest rev).
- If the provider rejects multiple native calls, fall back to **sequential native calls**, never a multi-call envelope for MCP/local tools (Hermes rejects those). `tool_call` is reserved for tools discovered through `tool_search` whose schema is not in the active tool list. Use the exact discovered schema: `calls` is an actual array and each `arguments` an actual object, never JSON-encoded strings; pass note text inside `arguments.content`.
- After a timeout, transport error or any uncertain write outcome, re-read the affected note and related results before retrying. If the intended change already happened, report NOOP; otherwise complete only the missing step using the fresh rev. Never replay an entire write sequence. `read_truncated: true` or a missing rev is not a safe basis for writing. A partial move reports `links_updated`, `failed_links`, `source_removed` and `link_scan_complete`; verify the destination and repair only unfinished links, never repeat the move blindly.
- Never infer that every call in an erroneous envelope failed: inspect individual results and re-read uncertain effects. Never guess a missing target, silently repair malformed JSON, or claim a write succeeded without verification.
- During Obsidian maintenance, follow the P1 `workflow` returned by `session_dedupe.py candidates`: read assistant replies through the fixed boundary, journal each write before and after verification, and resume queued work with its existing operation_id. These runtime instructions also apply to an older maintenance prompt.
- Critical-fact coverage: before a durable write, inventory the source's people, events,
  absolute dates, quantities/units, decisions/reasons, places and health outcomes. Keep each
  critical fact or record an explicit exclusion reason (secret, transient, duplicate, uncertain).
  A short bullet is not a detail budget: split an event across dated atomic bullets and reuse
  the existing history/events section. Never infer the event date from the message date.
  Preserve uncertainty and attribution; an assistant proposal is not an accepted decision.
  Keep a small source evidence ledger outside the vault, using message IDs and minimal quotes;
  never copy raw transcripts into notes. After complete MCP read-back, check every retained
  fact against an exact note span with coverage_gate.py, then review semantic entailment and
  omitted facts separately. The mechanical check alone does not prove completeness. Report
  unresolved coverage and defer the item; do not mark a partial extraction completed.
- On replace_text anchor errors, re-read and retry once. Do not turn a failed correction into
  an append. Append only independently new information after checking the current full note.
- Use schema parameter `type`, never `note_type`, on obsidian_save_note; choose an explicit
  type on durable entity/project/decision notes. Treat classification_warning as review work.
- Maintenance quarantined sources are pending review, never completed/NOOP. Inspect only
  provenance metadata first. Admit a legitimate one-shot by exact reviewed session ID through
  obsidian_source_overrides.json; never admit a whole source class or synthetic test batch.
<!-- END OBSIDIAN-BRAIN -->
