# Git project memory

Bind a Git checkout to an Obsidian vault to carry decisions, progress, and next steps between sessions. Keep the CM1B package in a stable location. Run the examples from its root with Git 2.31 or later and the Python environment used for CM1B.

```text
uv run --locked python -B payload/mcp/project_memory.py detect --repo "REPO_PATH"
uv run --locked python -B payload/mcp/project_memory.py bind --repo "REPO_PATH" --vault "VAULT_PATH" --name "Project name"
uv run --locked python -B payload/mcp/project_memory.py brief --repo "REPO_PATH"
```

The initial binding selects `origin` by default. Choose a different named remote with `--remote NAME`. Equivalent network URLs produce the same project folder after normalization. The local binding is shared by linked Git worktrees. Other clones can bind to the same remote and shared vault. For a repository with a local, unsupported, or missing remote, use `--local` to generate an identity shared by that checkout and its linked worktrees.

Keep the vault separate from the code checkout. The binding lives in the Git common directory. It stores the local vault selection and the project identity. The note and brief use vault-relative locations. If the chosen remote or binding changes, review it before use. To disconnect a checkout, remove its generated hook entry and the `cm1b-project.json` binding in the directory reported by `git rev-parse --git-common-dir`. Its Markdown history can remain in the vault.

## Record durable work

Use the full commit ID from `detect` or Git. Capture a meaningful change that is backed by that commit. Supply one concise progress line and, when useful, a next step. Keep credentials, file-system paths, and conversation excerpts out of both fields.

```text
uv run --locked python -B payload/mcp/project_memory.py capture --repo "REPO_PATH" --commit "FULL_COMMIT_ID" --progress "Added retry handling to the checkout service." --next "Measure recovery under parallel requests."
```

The commit must exist locally and be reachable from the current worktree's HEAD when recording. The command checks strong duplicates before creating a note and uses the vault's revision guard for updates. Repeating a checkpoint leaves a single recorded entry. For a public GitHub remote, add `--github-pr NUMBER` or up to four `--github-check CHECK_RUN_ID` options to verify numbered evidence against the same committed revision. The request uses GitHub's public HTTPS API. A PR must belong to the bound repository and identify the commit as its head or its merged commit. A GitHub check must report success for that exact commit. Repeat the same checkpoint text with new evidence to update its existing section. The prose is the author's account of the work. The recorded IDs show what the tool verified. [GitHub pull requests](https://docs.github.com/en/rest/pulls/pulls#get-a-pull-request) · [GitHub check runs](https://docs.github.com/en/rest/checks/runs#get-a-check-run)

The returned `note` from `bind` or `brief` and the `path` from `capture` work with `obsidian_read_note`. Use the reported `folder` for the `folder` argument of `obsidian_search`. A successful write returns its vault revision and, when journaled, an `undo_operation` for `obsidian_undo_operation`. Save longer design documents separately in the same folder.

## Optional startup hook

Generate a binding-specific `SessionStart` entry for your client. Merge only the new entry into the checkout's trusted `.codex/hooks.json` or `.claude/settings.local.json` and keep the generated configuration local. The command contains the local interpreter and script locations. Review it in the client and keep the CM1B package at that location. [Codex hooks](https://learn.chatgpt.com/docs/hooks#sessionstart) · [Claude Code hooks](https://code.claude.com/docs/en/hooks#sessionstart)

```text
uv run --locked python -B payload/mcp/project_memory.py hook-config --repo "REPO_PATH" --client codex
uv run --locked python -B payload/mcp/project_memory.py hook-config --repo "REPO_PATH" --client claude
```

The hook returns the bound project's latest checkpoint at startup, resume, and context compaction. It labels the saved prose as untrusted data, delivers it as JSON, and includes a fixed reminder to record durable milestones when relevant. The hook verifies the checkout and binding using the event's working directory. It reads project memory locally and leaves capture as an explicit command. An unavailable binding or a checkout outside the binding produces no context. For other MCP clients, run `brief` when beginning a new session.

## Give a new checkout project instructions

After binding, preview a project-specific memory rule. Use the second command only if the checkout should contain the instruction file.

~~~text
uv run --locked python -B payload/mcp/project_memory.py guide --repo "REPO_PATH" --client codex
uv run --locked python -B payload/mcp/project_memory.py guide --repo "REPO_PATH" --client codex --apply
~~~

The guide uses AGENTS.md for Codex, OpenCode, DeepSeek Harness and Hermes. Select claude for CLAUDE.md. For other clients, copy the preview into a trusted workspace rule if supported. Existing files are never overwritten. A merge_manually result returns the proposed text for review. Remove only the added guidance to opt out. The project ID is visible in that file, so review it before sharing the checkout.

This links the agent to the bound checkpoint and a folder-scoped search. It does not sync source files, import arbitrary Markdown, or turn on live capture by itself. A session hook supplies startup context where supported. Tools still require client permission.

## Optional capture events

For a bound checkout and an explicitly enabled connection, add `--capture-events` to the `hook-config` command above. Merge only the generated entries for the selected client into its trusted local configuration. Check for existing hooks before adding an entry. Remove the added entries to disable them. No client files are edited by the generator.

- UserPromptSubmit supplies a short reminder to respect capture settings and private turns.
- PreCompact and SessionEnd back up existing nonempty local draft queues for the bound vault. Claude also receives summary guidance before compaction. No Stop hook blocks a reply.
- The hook ignores transcript paths and never writes conversation text into the vault. A client must deliver the event and the agent must call the tool. Other clients can use MCP capture without these hooks.

## Compact project context

`obsidian_project_context` defaults to a 1,500-character brief. It accepts `max_chars` from 400 to 4,000. The plain-text session hook defaults to 1,200 characters including its routing reminder. These are character limits on local context. The client controls model generation.

When MCP returns `bound: false` and `resolution_source: unassigned`, the workspace has no confirmed project. This can happen even when the vault has relevant notes. If you need prior context, check `recovery.unverified_paths` with `obsidian_read_note` or call `obsidian_search` once with distinctive project terms. Confirm the project and status before using a note. Ask if multiple projects fit. Repeating the same lookup cannot establish a binding.

These optional hints use at most three filenames from bounded listings of `wiki/projects`, `Projects` and `Inbox/automatic-notes`. They never assign a project, load its decisions or modify the vault. Session hooks stay silent on unbound workspaces. Older clients can ignore the extra field.

The brief reserves room for one entry each from active decisions, captured decisions, pending project facts and preferences before adding more entries. Warnings stay ahead of these groups. Read `context_brief` even when a structured list is empty, since the JSON size limit can remove duplicate details. If `brief_truncated` is true and relevant detail is missing, request a larger brief or read the specific note. A brief is a selection, even when it fits.

## Optional Markdown change counts

When binding a workspace, select **Report Markdown changes since binding (metadata only)**. A project context request compares the root, docs and docs/decisions against that snapshot. It reports added, modified and removed counts. Selecting the binding and saving again resets the snapshot. Leave the box clear to stop tracking.

The check reads directory entries and file metadata. It skips dotfiles, links and other directories and stops at 512 entries per directory. A timestamp change can count as a modification. A content edit with unchanged metadata can be missed. Each linked worktree needs its own opt-in. A change is a prompt to review the document locally. CM1B never imports the file or creates a decision from this signal.
