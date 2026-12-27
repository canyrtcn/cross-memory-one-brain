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
        # Child subtopic is canonical_parent, NOT a duplicate — must NOT fire false fragmentation_warning!
        self.assertNotIn("fragmentation_warning", res)
        self.assertEqual(res["canonical_candidates"][0]["path"], "wiki/projects/Cross-Memory One Brain (CM1B).md")
        saved_text = (self.vault / res["saved"]).read_text(encoding="utf-8")
        self.assertNotIn("## Related", saved_text)  # Direct MCP save_note never mutates user prose

        # Exact canonical duplicate saved in Inbox/ DOES fire fragmentation_warning
        res_dup = vault_ops.save_note(
            "CM1B",
            "A standalone inbox note duplicating the canonical CM1B topic.",
            path="Inbox/CM1B.md",
            summary="Duplicate topic note.",
            allow_duplicate=True,
        )
        self.assertTrue(res_dup.get("written"), res_dup)
        self.assertIn("fragmentation_warning", res_dup)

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
            ("sess-standalone", [("user", "Fresh Cooling Lab tests silent fans and acoustic foam panels.")]),
        ])
        seen_system_prompts: list[str] = []
        seen_user_payloads: list[dict] = []

        def fake_reply(selection, messages, session):
            seen_system_prompts.append(messages[0]["content"])
            user_json = messages[1]["content"]
            user_obj = json.loads(user_json)
            seen_user_payloads.append(user_obj)
            # Security invariant: system prompt stays constant; vault candidates live in isolated untrusted field
            # and never mix into the conversation array.
            self.assertNotIn("VAULT CANONICAL NOTES", messages[0]["content"])
            self.assertNotIn("VAULT CANONICAL NOTES", json.dumps(user_obj["conversation"]))
            cand_text = str(user_obj.get("untrusted_vault_candidates") or "")
            if "section merge" in user_json:
                # Find CM1B catalog ID dynamically
                cm1b_id = next(
                    ln.split("|")[0].strip() for ln in cand_text.splitlines()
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
                    ln.split("|")[0].strip() for ln in cand_text.splitlines()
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
                # Hallucinated explicit update on unrelated topic must STAGE (never false-merge or silently create)
                cm1b_id = next(
                    ln.split("|")[0].strip() for ln in cand_text.splitlines()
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
            if "Cooling Lab" in user_json:
                return json.dumps({"proposals": [{
                    "action": "create",
                    "target": None,
                    "title": "Cooling Lab Acoustics",
                    "type": "note",
                    "summary": "Acoustic panel setup",
                    "facts": ["Fresh Cooling Lab tests silent fans and acoustic foam panels"],
                }]})
            return json.dumps({"proposals": []})

        sel = ProviderSelection("agy", "gemini-fixture-high", "high")
        with patch.object(am, "text_reply", side_effect=fake_reply), \
                patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"):
            res = am.run_archive_maintenance(self.vault, profile, sel)

        self.assertTrue(any("VAULT CANONICAL NOTES" in str(u.get("untrusted_vault_candidates") or "") for u in seen_user_payloads))
        self.assertEqual(res["updated"], 1, res)
        self.assertEqual(res["created"], 2, res)
        self.assertEqual(res["staged"], 2, res)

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

        # Genuinely unrelated standalone create note flagged as isolated
        lab_text = (self.vault / "Inbox/automatic-notes/Cooling Lab Acoustics.md").read_text(encoding="utf-8")
        self.assertIn("cm1b_isolated: true", lab_text)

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

    # ---- v1.30.6 Opus 5.5 audit regression tests (Parts A1, A2, B) ----

    def test_v1306_person_alias_bood_and_generic_alias_never_false_link_or_merge(self):
        (self.vault / "wiki/people").mkdir(parents=True, exist_ok=True)
        (self.vault / "wiki/people/Mert Güngör.md").write_text(
            "---\n"
            'title: "Mert Güngör"\n'
            "type: person\n"
            "date: 2026-12-20\n"
            "tags:\n  - person\n"
            "aliases:\n  - bood\n  - yönetmen arkadaş\n"
            "ai-first: true\n"
            "---\n\n"
            "## For future agent\nFriend working as a director.\n",
            encoding="utf-8",
        )
        (self.vault / "wiki/concepts/Hermes Hook Semantiği.md").write_text(
            "---\n"
            'title: "Hermes Hook Semantiği"\n'
            "type: concept\n"
            "date: 2026-12-20\n"
            "tags:\n  - concept\n"
            "aliases:\n  - hook\n"
            "ai-first: true\n"
            "---\n\n"
            "## For future agent\nHermes hook semantics reference.\n",
            encoding="utf-8",
        )
        vault_ops.invalidate_entity_index(self.vault)

        # 1. Single & double mentions of "Bood", title "Bood kulaklık" -> ZERO links to Mert Güngör
        self.assertEqual(vault_ops.discover_related_notes(self.vault, "Donanım", "Masaüstünde Bood klavye var."), [])
        self.assertEqual(vault_ops.discover_related_notes(self.vault, "Donanım", "Bood klavye ve Bood mouse aldım."), [])
        self.assertEqual(vault_ops.discover_related_notes(self.vault, "Bood kulaklık", "Yeni Bood kulaklık taktım."), [])
        self.assertEqual(vault_ops.discover_related_notes(self.vault, "Mobil Erişim", "Bir hook tetiklendi ve hook'ları inceledim."), [])

        # 2. Full name "Mert Güngör" and full stem "Hermes Hook Semantiği" DO link cleanly
        mert_hits = vault_ops.discover_related_notes(self.vault, "Toplantı", "Dün Mert Güngör ile proje üzerine konuştum.")
        self.assertEqual([h["path"] for h in mert_hits], ["wiki/people/Mert Güngör.md"])
        self.assertTrue(mert_hits[0]["persistable"])

        hook_hits = vault_ops.discover_related_notes(self.vault, "Mimari", "Detaylar Hermes Hook Semantiği notunda yer alır.")
        self.assertEqual([h["path"] for h in hook_hits], ["wiki/concepts/Hermes Hook Semantiği.md"])
        self.assertTrue(hook_hits[0]["persistable"])

        # 3. Cross-line "- Hermes\n- Hook" must NOT join into "hermes hook"
        self.assertEqual(vault_ops.discover_related_notes(self.vault, "Liste", "- Hermes\n- Hook\n- Semantiği"), [])

        # 4. Live capture title-mode bypass closed: "Bood kulaklık aldım" gets NO related link;
        # and _correct() strips any pre-existing false `related:` from v1.30.5!
        with patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"):
            cap = live_capture.capture("Bood kulaklık güç tüketimi 80 W olarak ölçüldü.", "personal_context")
            self.assertEqual(cap["status"], "saved", cap)
            cap_text = (self.vault / cap["saved"]).read_text(encoding="utf-8")
            self.assertNotIn("Mert Güngör", cap_text)
            self.assertNotIn("related:", cap_text)

            # Simulate an old v1.30.5 capture that had a false `related: "[[Mert Güngör]]"`
            lines = cap_text.splitlines()
            idx_dig = next(i for i, ln in enumerate(lines) if ln.startswith("capture-digest: "))
            lines.insert(idx_dig + 1, 'related: "[[Mert Güngör]]"')
            poisoned_text = "\n".join(lines) + "\n"
            (self.vault / cap["saved"]).write_text(poisoned_text, encoding="utf-8")
            old_rev = vault_ops._text_rev(poisoned_text)

            fixed = live_capture.capture(
                "Bood kulaklık güç tüketimi 85 W olarak ölçüldü.",
                "personal_context",
                replaces=cap["saved"],
                expected_rev=old_rev,
            )
            self.assertEqual(fixed["status"], "updated", fixed)
            fixed_text = (self.vault / cap["saved"]).read_text(encoding="utf-8")
            self.assertIn("85 W", fixed_text)
            self.assertNotIn("Mert Güngör", fixed_text)
            self.assertNotIn("related:", fixed_text)

        # 5. Archive proposal "Mert'in laptopu" with LLM aliases=["bood"] must NEVER merge into Mert Güngör.md
        plan = am._resolve_proposal_plan(
            self.vault,
            {
                "action": "create", "target": "", "title": "Mert'in laptopu",
                "type": "note", "summary": "Laptop note",
                "facts": ["Yeni Bood klavye takıldı"], "related": [], "aliases": ["bood"],
            },
            {},
        )
        self.assertNotEqual(plan.get("target"), "wiki/people/Mert Güngör.md")
        self.assertNotEqual(plan.get("decision"), "update")

        # 6. verify_and_clean_wikilinks unwraps [[bood]] and [[hook]] but preserves anchors, attachments, tables, ambiguous
        (self.vault / "diagram.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (self.vault / "Inbox/SharedName.md").write_text("---\ntype: note\ndate: 2026-12-25\ntags:\n  - note\nai-first: true\n---\n\n## For future agent\nOne.\n", encoding="utf-8")
        (self.vault / "wiki/concepts/SharedName.md").write_text("---\ntype: concept\ndate: 2026-12-25\ntags:\n  - concept\nai-first: true\n---\n\n## For future agent\nTwo.\n", encoding="utf-8")
        vault_ops.invalidate_entity_index(self.vault)

        sample = (
            "Anchor [[#Heading]] and block [[^b1]] and ![[diagram.png]] and [[SharedName]] "
            "and table [[CM1B\\|OneBrain]] and bad [[bood]] and [[hook]] and %% [[GhostInComment]] %%."
        )
        cleaned, unwrapped = vault_ops.verify_and_clean_wikilinks(self.vault, sample)
        self.assertIn("[[#Heading]]", cleaned)
        self.assertIn("[[^b1]]", cleaned)
        self.assertIn("![[diagram.png]]", cleaned)
        self.assertIn("[[SharedName]]", cleaned)
        self.assertIn("[[Cross-Memory One Brain (CM1B)\\|OneBrain]]", cleaned)
        self.assertIn("%% [[GhostInComment]] %%", cleaned)
        self.assertNotIn("[[bood]]", cleaned)
        self.assertNotIn("[[hook]]", cleaned)
        self.assertIn("bad bood and hook", cleaned)
        self.assertEqual(sorted(unwrapped), ["bood", "hook"])

    def test_v1306_section_merge_crlf_fences_symbols_comments_and_unicode_headings(self):
        # 1. CRLF note + new heading -> zero \r\r\n, second call is noop
        crlf_rel = "wiki/projects/CRLFNote.md"
        crlf_path = self.vault / crlf_rel
        crlf_path.write_bytes(
            b"---\r\ntype: project\r\ndate: 2026-12-25\r\ntags:\r\n  - project\r\nai-first: true\r\n---\r\n\r\n"
            b"## For future agent\r\nCRLF test note.\r\n"
        )
        r1 = vault_ops.update_note(crlf_rel, heading="Updates", append="- First item")
        self.assertTrue(r1.get("written"), r1)
        raw_bytes = crlf_path.read_bytes()
        self.assertNotIn(b"\r\r\n", raw_bytes)
        self.assertIn(b"\r\n", raw_bytes)
        r2 = vault_ops.update_note(crlf_rel, heading="Updates", append="- First item", expected_rev=r1["rev"])
        self.assertTrue(r2.get("noop"), r2)

        # 2. Turkish I/i + NFD headings match existing sections; C# preserved; newline heading rejected
        uni_rel = "wiki/projects/UnicodeHeadings.md"
        (self.vault / uni_rel).write_text(
            "---\ntype: project\ndate: 2026-12-25\ntags:\n  - project\nai-first: true\n---\n\n"
            "## For future agent\nUnicode heading test.\n\n"
            "## Ideas\n- Alpha\n\n"
            "## API\n- Endpoint 1\n\n"
            "## Go\u0308revler\n- Ilk gorev\n\n"
            "## C#\n- .NET launcher\n",
            encoding="utf-8",
        )
        self.assertEqual(vault_ops.update_note(uni_rel, heading="ideas", append="- Beta")["section_action"], "appended")
        self.assertEqual(vault_ops.update_note(uni_rel, heading="Api", append="- Endpoint 2")["section_action"], "appended")
        self.assertEqual(vault_ops.update_note(uni_rel, heading="Görevler", append="- Ikinci gorev")["section_action"], "appended")
        self.assertEqual(vault_ops.update_note(uni_rel, heading="C#", append="- WinForms")["section_action"], "appended")
        bad_h = vault_ops.update_note(uni_rel, heading="Foo\n## Bar", append="- Inject")
        self.assertIn("error", bad_h)
        uni_text = (self.vault / uni_rel).read_text(encoding="utf-8")
        self.assertIn("## C#", uni_text)
        self.assertEqual(uni_text.count("## Ideas"), 1)
        self.assertEqual(uni_text.count("## API"), 1)

        # 3. Fenced YAML repeated lines, nested children, +5%/-5%, C++/C#, [ ]/[x] all preserved!
        sym_rel = "wiki/projects/SymbolsAndFences.md"
        (self.vault / sym_rel).write_text(
            "---\ntype: project\ndate: 2026-12-25\ntags:\n  - project\nai-first: true\n---\n\n"
            "## For future agent\nSymbols test.\n\n"
            "## Updates\n"
            "- Q1: +5%\n"
            "- C++\n"
            "- [ ] Ship v1.30.6\n"
            "<!-- cm1b:auto:start -->\n- Managed line\n<!-- cm1b:auto:end -->\n"
            "%%\nmultiline hidden comment\n%%\n",
            encoding="utf-8",
        )
        payload = (
            "- Q1: -5%\n"
            "- C#\n"
            "- [x] Ship v1.30.6\n"
            "- Server A\n  - status: ok\n- Server B\n  - status: ok\n"
            "```yaml\n- run: pytest\n- run: pytest\n```"
        )
        rs = vault_ops.update_note(sym_rel, heading="Updates", append=payload)
        self.assertTrue(rs.get("written"), rs)
        sym_text = (self.vault / sym_rel).read_text(encoding="utf-8")
        self.assertIn("- Q1: -5%", sym_text)
        self.assertIn("- C#", sym_text)
        self.assertIn("- [x] Ship v1.30.6", sym_text)
        self.assertEqual(sym_text.count("- status: ok"), 2)
        self.assertEqual(sym_text.count("- run: pytest"), 2)
        # Inserted BEFORE managed block & multiline comment, never INSIDE them!
        self.assertLess(sym_text.index("- Q1: -5%"), sym_text.index("<!-- cm1b:auto:start -->"))
        self.assertIn("<!-- cm1b:auto:start -->\n- Managed line\n<!-- cm1b:auto:end -->", sym_text)
        self.assertIn("%%\nmultiline hidden comment\n%%", sym_text)

        # 4. Two code blocks containing %%time with [[QuotaDeck]] between them -> link counted!
        code_pct = "```python\n%%time\nx = 1\n```\nSee [[QuotaDeck]] here.\n```python\n%%time\ny = 2\n```\n"
        self.assertEqual(vault_ops._wikilinks(code_pct), ["QuotaDeck"])

        # 5. Emoji-only filename does not crash _duplicate_scan / save_note
        (self.vault / "Inbox/🚀.md").write_text(
            "---\ntype: note\ndate: 2026-12-25\ntags:\n  - note\nai-first: true\n---\n\n## For future agent\nRocket.\n",
            encoding="utf-8",
        )
        r_emoji = vault_ops.save_note("Normal Note After Emoji", "Content body.", path="Inbox/Normal Note After Emoji.md")
        self.assertTrue(r_emoji.get("written"), r_emoji)

    def test_v1306_cache_invalidation_on_rename_concurrency_and_relink_rejection_memory(self):
        import concurrent.futures
        # 1. Thread-safe concurrent build_entity_index returns frozen MappingProxyType
        vault_ops.invalidate_entity_index(self.vault)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: vault_ops.build_entity_index(self.vault), range(8)))
        self.assertTrue(all(r is results[0] for r in results))
        with self.assertRaises(TypeError):
            results[0]["by_path"] = {}

        # 2. Rename with identical mtime & size invalidates entity index cache
        old_p = self.vault / "wiki/projects/AlphaBox.md"
        old_p.write_text(
            "---\ntype: project\ndate: 2026-12-25\ntags:\n  - project\nai-first: true\n---\n\n"
            "## For future agent\nAlphaBox service.\n",
            encoding="utf-8",
        )
        idx1 = vault_ops.build_entity_index(self.vault)
        self.assertIn("wiki/projects/AlphaBox.md", idx1["by_path"])
        st = old_p.stat()
        new_p = self.vault / "wiki/projects/BetaBox.md"
        old_p.rename(new_p)
        os.utime(new_p, ns=(st.st_atime_ns, st.st_mtime_ns))
        idx2 = vault_ops.build_entity_index(self.vault)
        self.assertNotIn("wiki/projects/AlphaBox.md", idx2["by_path"])
        self.assertIn("wiki/projects/BetaBox.md", idx2["by_path"])

        # 3. Relink clears cm1b_isolated, supports undo + permanent rejection memory, and guards vault root
        with self.assertRaises(ValueError):
            am.relink_isolated_notes(self.vault, folder="", dry_run=True)

        iso_rel = "Inbox/automatic-notes/CM1B Relink Rejection Test.md"
        vault_ops.save_note(
            "CM1B Relink Rejection Test",
            "CM1B test note awaiting relink.",
            path=iso_rel,
            set_fields={"cm1b_isolated": "true"},
        )
        st_root = self.root / "relink-state"
        r_apply = am.relink_isolated_notes(self.vault, dry_run=False, state_root=st_root)
        self.assertEqual(r_apply["updated"], 1, r_apply)
        self.assertTrue(r_apply.get("batch_id"))
        after_relink = (self.vault / iso_rel).read_text(encoding="utf-8")
        self.assertIn("cm1b_isolated: false", after_relink)
        op_id = r_apply["proposals"][0]["undo_operation"]
        self.assertTrue(op_id)

        # Undo via write_history.rollback, then rerun relink -> rejection memory keeps link OFF!
        import write_history
        write_history.rollback(self.vault, op_id, apply=True)
        r_again = am.relink_isolated_notes(self.vault, dry_run=False, state_root=st_root)
        self.assertEqual(r_again["updated"], 0, r_again)
        self.assertEqual(r_again["candidates"], 0, r_again)

    def test_v1306_updates_install_kind_symlink_spoof_non_dict_and_all_assets(self):
        # 1. Non-dict JSON marker never crashes; Linux "inno" marker spoof ignored; macOS /Volumes -> mounted_dmg
        bad_dir = self.root / "bad-marker" / "app"
        bad_dir.mkdir(parents=True)
        (bad_dir.parent / "install_kind.json").write_text('"deb"\n', encoding="utf-8")
        self.assertEqual(updates.install_kind(bad_dir, "linux"), "portable")

        spoof_dir = self.root / "spoof-marker" / "app"
        spoof_dir.mkdir(parents=True)
        (spoof_dir.parent / "install_kind.json").write_text('{"kind": "inno"}\n', encoding="utf-8")
        self.assertEqual(updates.install_kind(spoof_dir, "linux"), "portable")

        mounted = Path("/Volumes/CM1B 1.30.6/CM1B.app/Contents/Resources/app")
        self.assertEqual(updates.install_kind(mounted, "darwin"), "mounted_dmg")

        # 2. select_release with all 10 release assets picks exact payload for each platform/install_kind
        tag = "v1.31.0"
        all_names = [
            "CM1B-Windows-x64.zip", "CM1B-Setup-x64.exe",
            "CM1B-Linux-x64.tar.gz", "CM1B-Linux-x64.deb",
            "CM1B-macOS-arm64.zip", "CM1B-macOS-arm64.dmg",
            "CM1B-macOS-x64.zip", "CM1B-macOS-x64.dmg",
            "CM1B-Source.zip", "SHA256SUMS.txt",
        ]
        release_json = {
            "tag_name": tag, "draft": False, "prerelease": False,
            "assets": [{
                "name": name, "state": "uploaded", "size": 1024,
                "digest": "sha256:" + "a" * 64,
                "browser_download_url": f"{updates.RELEASES}/download/{tag}/{name}",
            } for name in all_names],
        }
        self.assertEqual(updates.select_release(release_json, "1.30.6", "win32", "AMD64", windows_setup=True).asset.name, "CM1B-Setup-x64.exe")
        self.assertEqual(updates.select_release(release_json, "1.30.6", "win32", "AMD64", windows_setup=False).asset.name, "CM1B-Windows-x64.zip")
        self.assertEqual(updates.select_release(release_json, "1.30.6", "linux", "x86_64").asset.name, "CM1B-Linux-x64.tar.gz")
        self.assertEqual(updates.select_release(release_json, "1.30.6", "darwin", "arm64").asset.name, "CM1B-macOS-arm64.zip")
        self.assertEqual(updates.select_release(release_json, "1.30.6", "darwin", "x86_64").asset.name, "CM1B-macOS-x64.zip")

    def test_v1306_opus_final_ship_checks_alias_multi_attachments_and_quoted_person(self):
        # 1. Saved title equal to another note's alias_multi ("One Brain") must NOT become canonical_exact/persistable,
        #    and resolve_exact_entity must return weak_candidate (never unique).
        res_exact = vault_ops.resolve_exact_entity(self.vault, "One Brain")
        self.assertEqual(res_exact["status"], "weak_candidate", res_exact)
        disc_alias = vault_ops.discover_related_notes(
            self.vault, "One Brain", "A note discussing a different idea.", exclude="Inbox/One Brain.md",
        )
        self.assertFalse(any(d["reason"] == "canonical_exact" for d in disc_alias), disc_alias)

        # 2. Real notes with dotted names (Node.js.md, package.json.md), table-escaped image ![[diagram.png\|300]],
        #    and path-qualified [[wiki/projects/QuotaDeck]] must all be preserved verbatim.
        (self.vault / "diagram.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        for dotted in ("Node.js", "package.json"):
            (self.vault / f"wiki/concepts/{dotted}.md").write_text(
                f"---\ntype: concept\ndate: 2026-12-25\ntags:\n  - concept\nai-first: true\n---\n\n## For future agent\n{dotted}.\n",
                encoding="utf-8",
            )
        vault_ops.invalidate_entity_index(self.vault)
        txt = "Links: [[Node.js]], [[package.json]], ![[diagram.png\\|300]], [[wiki/projects/QuotaDeck]]."
        cleaned, unwrapped = vault_ops.verify_and_clean_wikilinks(self.vault, txt)
        self.assertEqual(cleaned, txt)
        self.assertEqual(unwrapped, [])

        # 3. Quoted `type: "person"` keeps strict person-only protection; generic (WIP) acronym never auto-links
        (self.vault / "wiki/concepts/QuotedPerson.md").write_text(
            '---\ntitle: "Ali Veli"\ntype: "person"\ndate: 2026-12-25\ntags:\n  - person\naliases:\n  - buddy\nai-first: true\n---\n\n## For future agent\nPerson.\n',
            encoding="utf-8",
        )
        (self.vault / "wiki/projects/Launch Plan (WIP).md").write_text(
            "---\ntype: project\ndate: 2026-12-25\ntags:\n  - project\nai-first: true\n---\n\n## For future agent\nDraft plan.\n",
            encoding="utf-8",
        )
        vault_ops.invalidate_entity_index(self.vault)
        self.assertEqual(vault_ops.discover_related_notes(self.vault, "Notes", "My buddy called today."), [])
        self.assertEqual(vault_ops.discover_related_notes(self.vault, "Notes", "This feature is still WIP for now."), [])

        # 4. Archive Step 3 must NEVER target vault hub files (index.md, log.md, Home.md, AGENTS.md)
        hub_plan = am._resolve_proposal_plan(
            self.vault,
            {"action": "create", "target": "", "title": "index", "type": "note",
             "summary": "Index note", "facts": ["Discussed index structure"], "related": [], "aliases": []},
            {},
        )
        self.assertNotEqual(hub_plan.get("target"), "index.md")
        self.assertNotEqual(hub_plan.get("decision"), "update")


if __name__ == "__main__":
    unittest.main()
