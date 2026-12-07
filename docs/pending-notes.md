# Pending Notes

Open CM1B and choose a **Vault**. **Integrations** manages client connections. **Pending Notes** shows drafts for the same vault, including drafts that still need a decision and those approved or saved. In a narrow window, the sidebar moves to the top. Use Control–Tab to switch views from the keyboard.

1. Open a draft. Use **Create note** for a new subject or **Append to note** for information that belongs with an existing topic. Choose an existing suggestion or enter the exact vault-relative Markdown path.
2. Select **Preview**. For an append, use **Current note** to read the existing text and **Draft to append** to return to the proposed addition.
3. Select **Approve** to record the exact draft and destination. For an ordinary draft, select **Save** to write the note. For a guarded archive draft, the verified maintenance worker applies the approval on a later run.
4. **Saved** reports a verified result. If the source or target changed, read a new preview before proceeding. If CM1B reports a similar note, check whether appending to it is appropriate.

The new managed Hermes maintenance prompt can stage reviewed drafts when a note deserves a place in the vault and its destination is ambiguous. Previously registered jobs retain their approved prompts until the operator updates them. A supported guarded archive profile can also expose previously verified drafts through the same screen. All previews are local. The list never sends note text, paths, or identities in a notification.

CM1B attempts one count-only notification when it observes new waiting drafts. The app checks while it is open. The managed Hermes prompt also attempts notification at the end of a run. The OS may suppress a notification when there is no graphical session or notifications are disabled. Pending items remain visible in the app and terminal.

## Terminal

Run these examples from the source directory with the selected vault path. The menu supports the same preview, approval, and save actions as the desktop app.

    uv run --locked python -B -m cm1b_install.review --vault "/path/to/vault" tui
    uv run --locked python -B -m cm1b_install.review --vault "/path/to/vault" list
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
