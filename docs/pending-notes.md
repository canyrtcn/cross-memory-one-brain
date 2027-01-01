# Pending Notes

## Optional AI review

If an archive draft needs confirmation, the model can suggest what to check, such as whether a cause was verified or when permission is required. These suggestions cannot authorize saving or rejection, even with automatic changes enabled. Sensitive drafts stay local. If you cannot confirm the claim, leave it pending.

Choose **AI review** in Pending Notes. The current pending draft starts selected. Click rows or press Space to change the selection, or use **Select all**. The selection is a snapshot of local pending drafts in one vault. Guarded archive entries, approvals, saved notes and rejections stay outside this flow.

**Get suggestions** is the default. It records decisions in local review history without changing vault notes. Before starting, check the provider and model shown above the list. AI review uses the portable maintenance model in Settings. An installation with only a legacy Hermes provider must first configure a supported maintenance model. The sandbox never sends requests.

Selected draft text and titles, dates, source categories, short excerpts from relevant notes and project rules, and counts of previous matching decisions can reach that provider. Even a local CLI may use a remote service. Common private requests and credential patterns are filtered locally. These checks cannot detect every secret. Keep confidential drafts unselected. The model receives numbered candidates and may return only predefined decisions and reason codes. Full conversation histories and credentials are excluded from the review prompt.

Enable **Apply safe changes after backup** for this run to allow creation under `Inbox/review/` or a verified append. CM1B snapshots the local queue and verifies a separate vault backup under the private review directory before writing. An empty or inaccessible vault can prevent backup. The original draft is preserved. The model cannot replace text, choose an arbitrary path, reject a draft, or merge notes on its own. Conflicts and uncertain cases stay pending. Select a result and press Enter to return to the ordinary draft review.

Use **Pause** to stop between requests. **History** shows decisions, the model, request count and reported token totals when available. Resume requires the same configured route. Saved changes are skipped on resume. **Undo batch** checks the write history before reverting and returns reverted drafts to pending. This removes files created by that batch and restores appended files. If the current files differ, CM1B stops to protect subsequent edits.

### Apply or skip suggestions

On the results page, tick one or more eligible suggestions. **Select all** or Ctrl+A (Command+A on Mac) selects only the eligible rows. **Apply selected** shows how many drafts will be saved or rejected. Confirm in the same panel. CM1B rechecks the current draft, source, local routing and target revisions without another model request. A rejection-only action backs up the queue. A write also requires a verified vault backup. **Skip selected** leaves those drafts pending. **Open draft** lets you decide manually, including when every suggestion is on hold.

Select the last suggestion on a draft card to reopen its report. Local privacy checks can hold a draft before a provider call. Reports created before verifiable suggestions were introduced are for reference only. Run a new review to apply a decision from those reports.

### Rejected drafts

Open **Rejected & archive**. Select drafts and choose **Archive selected** to hide them from the main list. In **Archive**, **Unarchive** restores the rejected state to the list. **Undo rejection** returns the selection to pending from either tab. Previous approvals and AI suggestions cannot be reused after reopening. These actions only change the local review queue.

## Manual review

Chat capture can send a similar fact here instead of silently dropping it. A suggested existing note is a candidate. Review its content before approving an append. No scheduled maintenance is needed to see local drafts.

Open CM1B and choose a **Vault**. **Integrations** manages client connections. **Pending Notes** shows drafts for the same vault, including drafts that still need a decision and those approved or saved. In a narrow window, the sidebar moves to the top. Use Control–Tab to switch views from the keyboard.

1. Select a draft to see the text that would be saved and the note it would go into. If a supported archive already verified both together, **Approve** is available from this view.
2. Choose **Append to note** and **Find note** to search by title or folder. Press Enter to use a match or Escape to keep the original path. Select **Review changes** to verify the destination. The preview highlights additions. **Raw Markdown** includes the complete result and its frontmatter.
3. **Approve** records the exact changes. For a local draft, select **Save** to write it now. For a guarded archive draft, the verified maintenance worker applies the approval on a later run. **Saved** appears after CM1B verifies the write.

**Reject** dismisses a pending or approved draft without writing to the vault. It clears approval and keeps a read-only record, including after backup and restore. Submitting the identical draft from the same source leaves it rejected. Saved notes and guarded archive drafts cannot be rejected here.

The opt-in managed Hermes job can save a grounded, durable fact to an existing note or create a note in `Inbox/automatic-notes/`. It stages a draft when an otherwise eligible fact still needs a destination decision or a fresh target revision. Previously registered jobs retain their approved prompts until the operator updates them. See [in-turn live capture](live-capture.md) for recording confirmed facts during the conversation.

Pending Notes loads the last recorded archive entries while checking the guarded provider in the background. A provider that supports batch previews returns verified text and any verified default change at once. Selecting these rows or viewing the same change again uses that in-memory result. An older provider may still need a separate check when opening a draft or reviewing a change. The public package supports the local draft queue out of the box. Guarded archive drafts require a separately installed, compatible provider for the selected Hermes profile. If the source, setup, or target needs fresh verification, CM1B checks it before accepting an approval.

A separate archive reader can display a verified comparison even when the archive writer needs attention. In that case, **Approve** stays disabled and the comparison explains why. CM1B asks the verified writer to authorize the exact displayed content and destination before enabling approval. If the writer cannot verify its setup or the change has moved on, the comparison remains read-only.

Archive excerpts and comparisons stay in the app session. The terminal JSON list contains status metadata. If maintenance holds the archive lock or verification times out, the screen keeps the available records and shows when to retry. If an approval times out, use **Refresh** to check its outcome before approving again.

CM1B attempts one count-only notification when it observes new waiting drafts. The app checks while it is open. The managed Hermes prompt also attempts notification at the end of a run. The OS may suppress a notification when there is no graphical session or notifications are disabled. Pending items remain visible in the app and terminal.

## Terminal

Run these examples from the source directory with the selected vault path. The menu supports the same preview, approval, and save actions as the desktop app.

    uv run --locked python -B -m cm1b_install.review --vault "/path/to/vault" tui
    uv run --locked python -B -m cm1b_install.review --vault "/path/to/vault" list
    uv run --locked python -B -m cm1b_install.review --vault "/path/to/vault" reject DRAFT_ID
    uv run --locked python -B -m cm1b_install.review --vault "/path/to/vault" notify
    uv run --locked python -B -m cm1b_install.review --vault "/path/to/vault" backup

The terminal also works without Tk. The list command returns JSON status without draft bodies. To stage Markdown explicitly, pipe it to the same command with `add --title "Draft title"`. Use `--hermes-home` to point the terminal at a different initialized guarded profile.

## Window controls

| Desktop | Resize, minimize, maximize | Full screen |
| --- | --- | --- |
| Windows | Drag a window edge. Use the title-bar buttons or the system menu. | Select **Full screen** or press F11. Escape exits. |
| macOS | Drag a window edge. Use the yellow minimize and green full-screen controls. Use the window's native zoom option to enlarge it in place. | Select **Full screen**, choose View → Full Screen, or press Control–Command–F. Escape exits CM1B full-screen mode. |
| Linux | Drag a window edge. The title-bar controls depend on the window manager. | Select **Full screen** or press F11. Escape exits when the window manager supports the full-screen request. |

The queue and preview sit side by side and stack when a narrow window has enough height. Run `python -m tkinter` to check whether the selected Python can open a native window. See [platform support](platform-support.md) for system dependencies.

## Local backups

**Back up drafts** creates a SHA-256-verified snapshot outside the vault. The daily local vault backup also snapshots the draft queue when one exists. The snapshot includes draft text, approval state, and saved receipts. It uses CM1B's per-user application state directory and is separate from the vault ZIP or Drive rotation. Keep a copy of verified snapshots in your private backup location if you need recovery after a disk failure.

The terminal `restore` command rebuilds a missing portable queue from its verified snapshot and requires fresh approval of previously approved drafts. It will not replace an existing queue. A supported guarded profile has its own separate local snapshot with the draft and effect journals and source watermarks. Restore that provider with its verified recovery procedure so the guard can recheck every authorization. When a draft backup fails, the daily receipt records the review failure separately from the vault backup.

### Choosing a destination

A verified draft without a destination gets an editable new note path. Choose Append to note to browse existing Markdown notes in the selected vault. Guarded archives list only supported wiki categories. A suggestion is optional. Select Review changes to verify the proposed text, target and current revision. Approve becomes available only for a valid comparison. Switching notes, changing the path or viewing the current note invalidates or hides that action. A guarded approval queues the change for maintenance. No note is written by opening the list or preview.
