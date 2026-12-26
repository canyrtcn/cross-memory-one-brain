"""Verify CM1B v1.30.5 Write Quality v2: section-merge, graph cohesion, entity linking, and installer guards."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import unittest
from unittest.mock import patch

_REPO = Path(__file__).resolve().parent.parent
for _p in (_REPO / "payload/mcp", _REPO / "payload/scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from cm1b_install import archive_maintenance as am
from cm1b_install.desktop import updates
from cm1b_install.maintenance_providers import ProviderSelection
import live_capture
import vault_ops
from payload.scripts.review_queue import Queue
from tests.filesystem import TemporaryDirectory


def _seed_canonical_vault(vault: Path) -> None:
    (vault / "wiki/projects").mkdir(parents=True, exist_ok=True)
    (vault / "wiki/concepts").mkdir(parents=True, exist_ok=True)
    (vault / "Inbox/automatic-notes").mkdir(parents=True, exist_ok=True)
    (vault / "Logs").mkdir(parents=True, exist_ok=True)
    (vault / "index.md").write_text("# Vault Index\n\n## Wiki - projeler\n\n## Inbox\n\n", encoding="utf-8")
    (vault / "wiki/projects/Cross-Memory One Brain (CM1B).md").write_text(
        "---\n"
        'title: "Cross-Memory One Brain (CM1B)"\n'
        "type: project\n"
        "date: 2026-12-20\n"
        "tags:\n  - project\n"
        "aliases:\n  - CM1B\n  - One Brain\n"
        "ai-first: true\n"
        "---\n\n"
        "## For future agent\n"
        "Local-first Obsidian MCP second brain project.\n\n"
        "## Overview\n"
        "- Active desktop and MCP server project.\n",
        encoding="utf-8",
    )
    (vault / "wiki/projects/QuotaDeck.md").write_text(
        "---\n"
        'title: "QuotaDeck"\n'
        "type: project\n"
        "date: 2026-12-20\n"
        "tags:\n  - project\n"
        "ai-first: true\n"
        "---\n\n"
        "## For future agent\n"
        "Desktop quota tracker for AI subscriptions.\n",
        encoding="utf-8",
    )


def _init_hermes_db(db_path: Path, sessions: list[tuple[str, list[tuple[str, str]]]]) -> None:
    con = sqlite3.connect(db_path)
    try:
        con.executescript(
            """
            CREATE TABLE sessions (
                id TEXT PRIMARY KEY, title TEXT, source TEXT,
                message_count INTEGER, started_at REAL, ended_at REAL, last_activity_at REAL
            );
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT,
                role TEXT, content TEXT, timestamp REAL
            );
            """
        )
        now = time.time()
        for sid, msgs in sessions:
            con.execute(
                "INSERT INTO sessions VALUES (?, ?, 'cli', ?, ?, ?, ?)",
                (sid, sid, len(msgs), now - 60, now - 10, now - 10),
            )
            for idx, (role, content) in enumerate(msgs):
                con.execute(
                    "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?, ?, ?, ?)",
                    (sid, role, content, now - 50 + idx),
                )
        con.commit()
    finally:
        con.close()


class WriteQualityV2Tests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix="cm1b-write-v2-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.vault = self.root / "vault"
        self.vault.mkdir()
        _seed_canonical_vault(self.vault)
        self.old_vault = os.environ.get("OBSIDIAN_VAULT_PATH")
        self.old_live = os.environ.get("OBSIDIAN_LIVE_CAPTURE")
        os.environ["OBSIDIAN_VAULT_PATH"] = str(self.vault)
        os.environ["OBSIDIAN_LIVE_CAPTURE"] = "1"
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        if self.old_vault is None:
            os.environ.pop("OBSIDIAN_VAULT_PATH", None)
        else:
            os.environ["OBSIDIAN_VAULT_PATH"] = self.old_vault
        if self.old_live is None:
            os.environ.pop("OBSIDIAN_LIVE_CAPTURE", None)
        else:
            os.environ["OBSIDIAN_LIVE_CAPTURE"] = self.old_live

    def test_update_note_section_merge_dedup_and_ambiguity_fail_closed(self):
        path = "wiki/projects/QuotaDeck.md"
        # First call creates ## Güncellemeler
        r1 = vault_ops.update_note(path, heading="Güncellemeler", append="- Tray icon fixed (2026-12-25)")
        self.assertTrue(r1.get("written"), r1)
        self.assertEqual(r1.get("section_action"), "created")

        # Add a second section after it to verify insertion stays inside ## Güncellemeler
        r_after = vault_ops.update_note(path, heading="Notlar", append="Plain prose paragraph.", expected_rev=r1["rev"])
        self.assertTrue(r_after.get("written"), r_after)

        # Second call to same heading (Turkish casefolded!) merges cleanly without duplicate heading
        r2 = vault_ops.update_note(
            path, heading="güncellemeler",
            append="- Tray icon fixed (2026-12-26)\n- Added Linux support (2026-12-26)",
            expected_rev=r_after["rev"],
        )
        self.assertTrue(r2.get("written"), r2)
        self.assertEqual(r2.get("section_action"), "appended")
        self.assertEqual(r2.get("deduped_lines"), 1)
        content = (self.vault / path).read_text(encoding="utf-8")
        self.assertEqual(content.count("## Güncellemeler"), 1)
        self.assertLess(content.index("Added Linux support"), content.index("## Notlar"))
        self.assertEqual(content.count("Tray icon fixed"), 1)

        # Repeating the exact same bullet returns noop without bumping rev
        r3 = vault_ops.update_note(
            path, heading="Güncellemeler",
            append="- Added Linux support (2026-12-27)",
            expected_rev=r2["rev"],
        )
        self.assertTrue(r3.get("noop"), r3)
        self.assertFalse(r3.get("written"))
        self.assertEqual(r3.get("section_action"), "noop")
        self.assertEqual(r3.get("rev"), r2["rev"])

        # Genuine duplicate H2 fails closed
        dup_path = self.vault / "wiki/projects/Ambiguous.md"
        dup_path.write_text(
            "---\ntype: project\ndate: 2026-12-25\ntags:\n  - project\nai-first: true\n---\n\n"
            "## For future agent\nTest note.\n\n## Updates\n- One\n\n## Updates\n- Two\n",
            encoding="utf-8",
        )
        r_amb = vault_ops.update_note("wiki/projects/Ambiguous.md", heading="Updates", append="- Three")
        self.assertFalse(r_amb.get("written"))
        self.assertIn("ambiguous heading", str(r_amb.get("error", "")).lower())

    def test_wikilinks_ignores_comments_tilde_fences_and_multi_backticks(self):
        sample = (
            "Real link [[QuotaDeck]] and ![[Cross-Memory One Brain (CM1B)#Overview]] and [[QuotaDeck\\|QD]].\n"
            "%% [[CommentedOut]] %%\n"
            "~~~markdown\n[[InsideTildeFence]]\n~~~\n"
            "````\n[[InsideFourBacktickFence]]\n````\n"
            "Inline ``[[InsideDoubleBackticks]]`` ignored.\n"
        )
        links = vault_ops._wikilinks(sample)
        self.assertEqual(links, ["QuotaDeck", "Cross-Memory One Brain (CM1B)", "QuotaDeck"])

    def test_save_note_graph_hints_never_mutate_prose_and_mask_entity_prefix(self):
        # Direct save_note with no wikilinks returns graph_hint + fragmentation_warning, leaving body untouched
        raw_content = "CM1B'nin v1.30.5 yazım kalitesi hedefleri ve grafik bağlantıları belirlendi."
        res = vault_ops.save_note(
            "CM1B Benchmark Planı",
            raw_content,
            path="Inbox/CM1B Benchmark Planı.md",
            summary="CM1B yazım hedefleri.",
        )
        self.assertTrue(res.get("written"), res)
        self.assertIn("related_notes", res)
        self.assertIn("canonical_candidates", res)
        self.assertIn("graph_hint", res)
        self.assertIn("fragmentation_warning", res)
        self.assertEqual(res["canonical_candidates"][0]["path"], "wiki/projects/Cross-Memory One Brain (CM1B).md")
        saved_text = (self.vault / res["saved"]).read_text(encoding="utf-8")
        self.assertNotIn("## Related", saved_text)  # Direct MCP save_note never mutates user prose

        # Distinct subtopic in same project is NOT false-blocked by duplicate guard
        res2 = vault_ops.save_note(
            "CM1B Installer Notes",
            "Windows Inno Setup and macOS DMG installer notes for [[Cross-Memory One Brain (CM1B)]].",
            path="Inbox/CM1B Installer Notes.md",
            summary="CM1B cross-OS installer notes.",
        )
        self.assertTrue(res2.get("written"), res2)
        self.assertNotIn("duplicate_warning", res2)
        self.assertNotIn("graph_hint", res2)  # Already linked to canonical parent!

    def test_vault_health_surfaces_peer_isolated_and_fragmented_topics(self):
        # Create an index-only isolated automatic note
        vault_ops.save_note(
            "QuotaDeck Arayüz Detayı",
            "QuotaDeck penceresi koyu tema kullanıyor.",
            path="Inbox/automatic-notes/QuotaDeck Arayüz Detayı.md",
            summary="QuotaDeck UI detail.",
        )
        health = vault_ops.vault_health()
        # index.md links to it so legacy `orphans` does not include it
        self.assertNotIn("Inbox/automatic-notes/QuotaDeck Arayüz Detayı.md", health["orphans"]["sample"])
        # New `peer_isolated` DOES catch it!
        self.assertIn("Inbox/automatic-notes/QuotaDeck Arayüz Detayı.md", health["peer_isolated"]["sample"])
        self.assertLess(health["graph_cohesion_pct"], 100.0)
        self.assertGreaterEqual(health["fragmented_topics"]["count"], 1)
        frag_paths = [row["canonical_path"] for row in health["fragmented_topics"]["sample"]]
        self.assertIn("wiki/projects/QuotaDeck.md", frag_paths)

    def test_live_capture_auto_links_canonical_entity_and_preserves_correction(self):
        with patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"):
            first = live_capture.capture(
                "CM1B workstation test cache uses 16 GB of local disk space.",
                "project_fact",
            )
            self.assertEqual(first["status"], "saved", first)
            rel = first["saved"]
            raw = (self.vault / rel).read_text(encoding="utf-8")
            self.assertIn("[[Cross-Memory One Brain (CM1B)]]", raw)
            # Shows up in backlinks immediately!
            bl = vault_ops.backlinks("Cross-Memory One Brain (CM1B)")
            self.assertIn(rel, bl["backlinks"])

            # Single-measurement _correct() STILL works and preserves `related:`
            updated = live_capture.capture(
                "CM1B workstation test cache uses 32 GB of local disk space.",
                "project_fact",
                replaces=rel,
                expected_rev=first["rev"],
            )
            self.assertEqual(updated["status"], "updated", updated)
            raw2 = (self.vault / rel).read_text(encoding="utf-8")
            self.assertIn("32 GB", raw2)
            self.assertIn("[[Cross-Memory One Brain (CM1B)]]", raw2)

    def test_archive_maintenance_v2_catalog_routing_links_and_zero_broken_links(self):
        profile = self.root / "hermes-profile"
        (profile / "cache").mkdir(parents=True)
        _init_hermes_db(profile / "state.db", [
            ("sess-update", [("user", "CM1B v1.30.5 added section merge and graph cohesion checks.")]),
            ("sess-subtopic", [("user", "QuotaDeck v0.2.0 benchmark design compares tray polling intervals and links to CM1B.")]),
            ("sess-conflict", [("user", "QuotaDeck switched to tray mode v0.3.0.")]),
            ("sess-hallucinated", [("user", "Brand new Hardware Rig uses silent fans and custom airflow.")]),
        ])
        seen_system_prompts: list[str] = []

        def fake_reply(selection, messages, session):
            seen_system_prompts.append(messages[0]["content"])
            user_json = messages[1]["content"]
            # Catalog must NOT pollute user transcript payload
            self.assertNotIn("VAULT CANONICAL NOTES", user_json)
            if "section merge" in user_json:
                # Find CM1B catalog ID dynamically
                cm1b_id = next(
                    ln.split("|")[0].strip() for ln in messages[0]["content"].splitlines()
                    if "Cross-Memory One Brain (CM1B)" in ln
                )
                return json.dumps({"proposals": [{
                    "action": "update",
                    "target": cm1b_id,
                    "title": "CM1B",
                    "type": "project",
                    "summary": "CM1B v1.30.5 write upgrades",
                    "facts": ["CM1B v1.30.5 added section merge and graph cohesion checks"],
                }]})
            if "tray polling intervals" in user_json:
                return json.dumps({"proposals": [{
                    "action": "create",
                    "target": None,
                    "title": "QuotaDeck Tray Polling Design",
                    "type": "decision",
                    "summary": "Tray polling benchmark design",
                    "facts": [
                        "QuotaDeck v0.2.0 benchmark design compares tray polling intervals and links to [[CM1B]] and [[Ghost Nonexistent Note]]"
                    ],
                }]})
            if "v0.3.0" in user_json:
                # Conflict: LLM says target=CM1B ID, but title is QuotaDeck! Must NOT false-merge into CM1B!
                cm1b_id = next(
                    ln.split("|")[0].strip() for ln in messages[0]["content"].splitlines()
                    if "Cross-Memory One Brain (CM1B)" in ln
                )
                return json.dumps({"proposals": [{
                    "action": "update",
                    "target": cm1b_id,
                    "title": "QuotaDeck",
                    "type": "project",
                    "summary": "Conflicting target test",
                    "facts": ["QuotaDeck switched to tray mode v0.3.0"],
                }]})
            if "Hardware Rig" in user_json:
                # Hallucinated target on unrelated topic must NOT false-merge into CM1B
                cm1b_id = next(
                    ln.split("|")[0].strip() for ln in messages[0]["content"].splitlines()
                    if "Cross-Memory One Brain (CM1B)" in ln
                )
                return json.dumps({"proposals": [{
                    "action": "update",
                    "target": cm1b_id,
                    "title": "Hardware Rig Airflow",
                    "type": "note",
                    "summary": "Silent fan setup",
                    "facts": ["Brand new Hardware Rig uses silent fans and custom airflow"],
                }]})
            return json.dumps({"proposals": []})

        sel = ProviderSelection("agy", "gemini-fixture-high", "high")
        with patch.object(am, "text_reply", side_effect=fake_reply), \
                patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"):
            res = am.run_archive_maintenance(self.vault, profile, sel)

        self.assertTrue(any("VAULT CANONICAL NOTES" in sp for sp in seen_system_prompts))
        self.assertEqual(res["updated"], 1, res)
        self.assertEqual(res["created"], 2, res)
        self.assertEqual(res["staged"], 1, res)

        # Canonical CM1B note was updated cleanly under ## Updates, NOT overwritten by QuotaDeck conflict
        cm1b_text = (self.vault / "wiki/projects/Cross-Memory One Brain (CM1B).md").read_text(encoding="utf-8")
        self.assertIn("section merge and graph cohesion checks", cm1b_text)
        self.assertNotIn("v0.3.0", cm1b_text)
        self.assertNotIn("Hardware Rig", cm1b_text)

        # Subtopic note got parent + ## Related + alias-resolved [[Cross-Memory One Brain (CM1B)|CM1B]] + 0 broken links!
        sub_path = self.vault / "Inbox/automatic-notes/QuotaDeck Tray Polling Design.md"
        self.assertTrue(sub_path.is_file())
        sub_text = sub_path.read_text(encoding="utf-8")
        self.assertIn('parent: "[[QuotaDeck]]"', sub_text)
        self.assertIn("## Related", sub_text)
        self.assertIn("[[QuotaDeck]]", sub_text)
        self.assertIn("[[Cross-Memory One Brain (CM1B)", sub_text)
        self.assertNotIn("[[Ghost Nonexistent Note]]", sub_text)
        self.assertIn("Ghost Nonexistent Note", sub_text)  # Unwrapped cleanly, text preserved!
        val = vault_ops.validate_note("Inbox/automatic-notes/QuotaDeck Tray Polling Design.md")
        self.assertTrue(val["ok"], val)

        # Unrelated note flagged as isolated instead of false-merged
        rig_text = (self.vault / "Inbox/automatic-notes/Hardware Rig Airflow.md").read_text(encoding="utf-8")
        self.assertIn("cm1b_isolated: true", rig_text)

        # Obsidian-illegal wikilink chars (#, ^, [, ]) and Windows reserved names must be sanitized
        safe_path = am._safe_automatic_path("C# Launcher PR #42 [Draft]^1")
        for ch in ("#", "^", "[", "]"):
            self.assertNotIn(ch, safe_path)
        self.assertEqual(am._safe_automatic_path("CON"), "Inbox/automatic-notes/CON Note.md")
        self.assertEqual(am._safe_automatic_path("NUL."), "Inbox/automatic-notes/NUL Note.md")

    def test_opus_audit_hardening_overlap_catalog_batch_merge_and_embed_unwrap(self):
        # 1. _proposal_overlaps_entity must reject generic words ("project", "release", "2026")
        eidx = vault_ops.build_entity_index(self.vault)
        cm1b_path = "wiki/projects/Cross-Memory One Brain (CM1B).md"
        generic_prop = {
            "title": "Project Release 2026",
            "facts": ["Planned a release update for 2026 project status"],
            "aliases": [],
        }
        self.assertFalse(am._proposal_overlaps_entity(generic_prop, cm1b_path, eidx))

        # 2. _cat_safe blocks prompt-injection delimiters, emails, and secrets
        self.assertEqual(am._cat_safe("Clean | Title\nInjected"), "Clean Title Injected")
        self.assertEqual(am._cat_safe("user" + "@" + "example.com"), "")
        self.assertEqual(am._cat_safe("sk-" + "proj-AbCdEfGhIjKlMnOpQrSt1234"), "")

        # 3. _norm_cid normalizes lowercase / wrapped IDs
        self.assertEqual(am._norm_cid("p1"), "P1")
        self.assertEqual(am._norm_cid("[[P2]]"), "P2")
        self.assertEqual(am._norm_cid("C4 - Summary"), "C4")
        self.assertEqual(am._norm_cid("null"), "")

        # 4. Same-batch duplicate entity titles merge cleanly in validate_proposals
        records = [{"role": "user", "content": "Alpha Engine added caching and logging in v2."}]
        valid, _ = am.validate_proposals([
            {"title": "Alpha Engine", "facts": ["Alpha Engine added caching in v2"], "related": ["p1"]},
            {"title": "alpha engine", "facts": ["Alpha Engine added logging in v2"], "related": ["[[P2]]"]},
        ], records)
        self.assertEqual(len(valid), 1)
        self.assertEqual(len(valid[0]["facts"]), 2)
        self.assertEqual(valid[0]["related"], ["P1", "P2"])

        # 5. Unresolved ![[embed]] unwraps cleanly without stray '!'
        cleaned, unwrapped = vault_ops.verify_and_clean_wikilinks(self.vault, "See ![[MissingImage]] and ![[QuotaDeck]]")
        self.assertEqual(cleaned, "See MissingImage and ![[QuotaDeck]]")
        self.assertEqual(unwrapped, ["MissingImage"])

    def test_relink_isolated_notes_dry_run_and_apply(self):
        vault_ops.save_note(
            "CM1B Eski Otomatik Not",
            "CM1B v1.28.0 sürümü paketlendi.",
            path="Inbox/automatic-notes/CM1B Eski Otomatik Not.md",
            summary="Old disconnected note.",
        )
        before = (self.vault / "Inbox/automatic-notes/CM1B Eski Otomatik Not.md").read_text(encoding="utf-8")
        dry = am.relink_isolated_notes(self.vault, dry_run=True)
        self.assertEqual(dry["candidates"], 1, dry)
        self.assertEqual(dry["updated"], 0)
        self.assertEqual((self.vault / "Inbox/automatic-notes/CM1B Eski Otomatik Not.md").read_text(encoding="utf-8"), before)

        applied = am.relink_isolated_notes(self.vault, dry_run=False)
        self.assertEqual(applied["updated"], 1, applied)
        after = (self.vault / "Inbox/automatic-notes/CM1B Eski Otomatik Not.md").read_text(encoding="utf-8")
        self.assertIn("## Related", after)
        self.assertIn("[[Cross-Memory One Brain (CM1B)]]", after)
        self.assertIn('parent: "[[Cross-Memory One Brain (CM1B)]]"', after)
        # Second pass is a clean noop
        again = am.relink_isolated_notes(self.vault, dry_run=False)
        self.assertEqual(again["candidates"], 0, again)

    def test_installer_kind_guards_in_updater(self):
        app_root = self.root / "opt-cm1b" / "app"
        app_root.mkdir(parents=True)
        for fname in ("pyproject.toml", "uv.lock"):
            (app_root / fname).write_bytes((_REPO / fname).read_bytes())
        (app_root.parent / "install_kind.json").write_text('{"kind": "deb"}\n', encoding="utf-8")
        self.assertEqual(updates.install_kind(app_root, "linux"), "deb")
        upd = updates.Updater(self.root / "upd-state", "linux", running=app_root)
        dummy_release = updates.Release("1.31.0", updates.Asset(updates.LINUX, 1024, "0" * 64))
        with self.assertRaises(updates.UpdateError) as ctx:
            upd.prepare(dummy_release)
        self.assertIn(".deb", str(ctx.exception))

        translocated = Path("/private/var/folders/xx/AppTranslocation/ABC/d/CM1B.app/Contents/Resources/app")
        self.assertEqual(updates.install_kind(translocated, "darwin"), "translocated")

    def test_non_hermes_client_archive_uses_same_canonical_graph_linking(self):
        fake_home = self.root / "fake-home"
        codex_dir = fake_home / ".codex/sessions/2026/12/26"
        codex_dir.mkdir(parents=True)
        (codex_dir / "rollout-1.jsonl").write_text(
            json.dumps({"role": "user", "content": "CM1B v1.30.5 adds native deb and dmg installers."}) + "\n",
            encoding="utf-8",
        )
        sel = ProviderSelection("agy", "gemini-fixture-high", "high")
        reply = json.dumps({"proposals": [{
            "action": "create",
            "target": None,
            "title": "CM1B Cross-OS Installers",
            "type": "decision",
            "summary": "Native installers for Windows, macOS, and Linux",
            "facts": ["CM1B v1.30.5 adds native deb and dmg installers"],
        }]})
        with patch.object(am, "text_reply", return_value=reply), \
                patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"):
            res = am.run_client_archive_maintenance(
                self.vault, "codex", sel, home=fake_home, state_root=self.root / "state",
            )
        self.assertEqual(res["created"], 1, res)
        created = self.vault / res["created_notes"][0]
        raw = created.read_text(encoding="utf-8")
        self.assertIn('parent: "[[Cross-Memory One Brain (CM1B)]]"', raw)
        self.assertIn("## Related", raw)
        self.assertIn("[[Cross-Memory One Brain (CM1B)]]", raw)


if __name__ == "__main__":
    unittest.main()
