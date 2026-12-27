"""Comprehensive tests for CM1B v1.31.0 Second Brain Knowledge Curation Lifecycle (Phases 1-4)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cm1b_install import archive_maintenance as am
from cm1b_install import project_context, wiki_gardener
from cm1b_install.maintenance_providers import ProviderSelection
from payload.mcp import knowledge_router, knowledge_schema, live_capture, project_bindings, server, vault_ops
from payload.scripts.review_queue import Queue
from tests.filesystem import TemporaryDirectory


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _build_realistic_vault(vault: Path) -> None:
    """Create a realistic miniature vault covering Pinlist collision, CM1B, Mert/bood, decisions, and orphans."""
    _write(vault / "index.md", "# Vault Index\n\n## Wiki - projeler\n\n- [[wiki/projects/Pinlist Projesi]]\n")
    # Root external-managed kanban task board colliding with canonical Pinlist project!
    _write(
        vault / "Pinlist.md",
        "---\nkanban-plugin: board\n---\n\n## To Do\n- [ ] Fix timer notification\n\n## Done\n- [x] Release v0.5.3\n",
    )
    _write(
        vault / "boards/Sprint Board.md",
        "---\ntype: board\n---\n\n## Backlog\n- [ ] Task A\n",
    )
    _write(
        vault / "wiki/projects/Pinlist Projesi.md",
        "---\n"
        "title: Pinlist Projesi\n"
        "type: project\n"
        "date: 2026-11-10\n"
        "tags:\n  - project\n  - pinlist\n"
        "aliases:\n  - Pinlist\n"
        "ai-first: true\n"
        "---\n\n"
        "## For future agent\n"
        "Pinlist is the desktop task and widget manager built by the user.\n\n"
        "## Overview\n"
        "- Built with local storage and desktop overlay support.\n",
    )
    _write(
        vault / "wiki/projects/Cross-Memory One Brain.md",
        "---\n"
        "title: Cross-Memory One Brain (CM1B)\n"
        "type: project\n"
        "date: 2026-11-28\n"
        "tags:\n  - project\n  - cm1b\n"
        "aliases:\n  - CM1B\n"
        "ai-first: true\n"
        "---\n\n"
        "## For future agent\n"
        "CM1B is a local-first MCP Second Brain connector for Obsidian.\n\n"
        "## Architecture\n"
        "- Pure stdlib MCP server + desktop companion app.\n",
    )
    _write(
        vault / "wiki/concepts/Video Workflow.md",
        "---\n"
        "title: Video Workflow\n"
        "type: concept\n"
        "date: 2026-12-19\n"
        "tags:\n  - concept\n  - video\n"
        "ai-first: true\n"
        "---\n\n"
        "## For future agent\n"
        "Default video generation workflow using Google Flow Veo and local render pipelines.\n",
    )
    _write(
        vault / "wiki/people/Mert Güngör.md",
        "---\n"
        "title: Mert Güngör\n"
        "type: person\n"
        "date: 2026-11-05\n"
        "tags:\n  - person\n"
        "aliases:\n  - bood\n"
        "ai-first: true\n"
        "---\n\n"
        "## For future agent\n"
        "Close friend working in film production.\n",
    )
    _write(
        vault / "wiki/decisions/Pinlist Bildirim Mimarisi.md",
        "---\n"
        "title: Pinlist Bildirim Mimarisi\n"
        "type: decision\n"
        "date: 2026-12-01\n"
        "status: active\n"
        "review_at: 2026-01-15\n"
        "project: \"[[Pinlist Projesi]]\"\n"
        "tags:\n  - decision\n"
        "ai-first: true\n"
        "---\n\n"
        "## For future agent\n"
        "Pinlist notifications use local native toast dispatch instead of polling.\n",
    )
    _write(
        vault / "wiki/decisions/Pinlist Eski Bildirim Kararı.md",
        "---\n"
        "title: Pinlist Eski Bildirim Kararı\n"
        "type: decision\n"
        "date: 2026-10-01\n"
        "status: superseded\n"
        "project: \"[[Pinlist Projesi]]\"\n"
        "tags:\n  - decision\n"
        "ai-first: true\n"
        "---\n\n"
        "## For future agent\n"
        "Old polling notification approach superseded by native toast dispatch.\n",
    )
    _write(
        vault / "wiki/preferences/Pinlist Stil Kuralı.md",
        "---\n"
        "title: Pinlist Stil Kuralı\n"
        "type: preference\n"
        "date: 2026-12-05\n"
        "project: \"[[Pinlist Projesi]]\"\n"
        "tags:\n  - preference\n"
        "ai-first: true\n"
        "---\n\n"
        "## For future agent\n"
        "Keep Pinlist desktop UI minimal without modal popups during capture.\n",
    )
    # Disconnected Inbox notes for Gardener tests
    _write(
        vault / "Inbox/automatic-notes/Pinlist Widget Kısayol Ayarı.md",
        "---\n"
        "title: Pinlist Widget Kısayol Ayarı\n"
        "type: note\n"
        "date: 2026-12-20\n"
        "tags:\n  - note\n"
        "ai-first: true\n"
        "---\n\n"
        "## For future agent\n"
        "Pinlist Projesi masaüstü widget kısayolu Alt+P olarak sabitlendi.\n\n"
        "- Pinlist Projesi widget penceresi Alt+P ile açılıp kapanır (2026-12-20)\n",
    )
    _write(
        vault / "Inbox/automatic-notes/CM1B Tanıtım Videosu Planı.md",
        "---\n"
        "title: CM1B Tanıtım Videosu Planı\n"
        "type: note\n"
        "date: 2026-12-22\n"
        "tags:\n  - note\n"
        "ai-first: true\n"
        "---\n\n"
        "## For future agent\n"
        "CM1B lansman tanıtım videosu için Video Workflow hattı kullanılacak.\n\n"
        "- CM1B demo kaydı Video Workflow ile hazırlanacak (2026-12-22)\n",
    )
    _write(
        vault / "wiki/troubleshooting/Dot Orb Render Hatası.md",
        "---\n"
        "title: Dot Orb Render Hatası\n"
        "type: troubleshooting\n"
        "date: 2026-12-10\n"
        "tags:\n  - troubleshooting\n"
        "ai-first: true\n"
        "---\n\n"
        "## For future agent\n"
        "Standalone WebGL shader precision fix for Dot Orb demo.\n",
    )


class KnowledgeCurationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory(prefix="cm1b-curation-")
        self.root = Path(self._tmp.name).resolve()
        self.vault = self.root / "vault"
        self.state = self.root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        _build_realistic_vault(self.vault)
        self._old_vault = os.environ.get("OBSIDIAN_VAULT_PATH")
        self._old_live = os.environ.get("OBSIDIAN_LIVE_CAPTURE")
        os.environ["OBSIDIAN_VAULT_PATH"] = str(self.vault)
        os.environ["OBSIDIAN_LIVE_CAPTURE"] = "1"
        vault_ops.invalidate_entity_index()

    def tearDown(self) -> None:
        if self._old_vault is None:
            os.environ.pop("OBSIDIAN_VAULT_PATH", None)
        else:
            os.environ["OBSIDIAN_VAULT_PATH"] = self._old_vault
        if self._old_live is None:
            os.environ.pop("OBSIDIAN_LIVE_CAPTURE", None)
        else:
            os.environ["OBSIDIAN_LIVE_CAPTURE"] = self._old_live
        vault_ops.invalidate_entity_index()
        self._tmp.cleanup()

    # ── Phase 1: Schema, roles, managed blocks & semantic health ──────────────

    def test_phase1_roles_external_managed_relation_matrix_and_cycles(self) -> None:
        pinlist_board = (self.vault / "Pinlist.md").read_text(encoding="utf-8")
        pinlist_proj = (self.vault / "wiki/projects/Pinlist Projesi.md").read_text(encoding="utf-8")

        self.assertTrue(knowledge_schema.is_external_managed("Pinlist.md", pinlist_board))
        self.assertTrue(knowledge_schema.is_external_managed("boards/Sprint Board.md", ""))
        self.assertFalse(knowledge_schema.is_external_managed("wiki/projects/Pinlist Projesi.md", pinlist_proj))

        self.assertEqual(knowledge_schema.classify_document_role("Pinlist.md", pinlist_board), "task-board")
        self.assertEqual(knowledge_schema.classify_document_role("wiki/projects/Pinlist Projesi.md", pinlist_proj), "project")
        self.assertEqual(knowledge_schema.classify_document_role("wiki/troubleshooting/Dot Orb Render Hatası.md", ""), "troubleshooting")
        self.assertEqual(knowledge_schema.classify_document_role("Inbox/live-captures/fact - 1234567890ab.md", ""), "capture")

        # External-managed forbids part_of/applies_to/supersedes, allows uses/relates_to.
        ok_p, _ = knowledge_schema.validate_relation("decision", "task-board", "part_of", target_external_managed=True)
        self.assertFalse(ok_p)
        ok_u, _ = knowledge_schema.validate_relation("project", "task-board", "uses", target_external_managed=True)
        self.assertTrue(ok_u)

        # Person forbids part_of/fixes/uses/supersedes, allows relates_to.
        ok_pp, _ = knowledge_schema.validate_relation("note", "person", "part_of")
        self.assertFalse(ok_pp)
        ok_pr, _ = knowledge_schema.validate_relation("note", "person", "relates_to")
        self.assertTrue(ok_pr)

        # Cycle detection across 1, 2, and 3 hops.
        pmap = {"b.md": "a.md", "c.md": "b.md"}
        self.assertTrue(knowledge_schema.would_create_parent_cycle("a.md", "a.md", pmap))
        self.assertTrue(knowledge_schema.would_create_parent_cycle("a.md", "b.md", pmap))
        self.assertTrue(knowledge_schema.would_create_parent_cycle("a.md", "c.md", pmap))
        self.assertFalse(knowledge_schema.would_create_parent_cycle("d.md", "c.md", pmap))

    def test_phase1_save_and_update_project_relations_and_curation_health(self) -> None:
        # Refuses external-managed task board as project parent!
        bad = vault_ops.save_note(
            "Pinlist Yeni Özellik",
            "Pinlist yeni özellik detayları.",
            note_type="decision",
            project="Pinlist.md",
        )
        self.assertIn("error", bad)
        self.assertFalse(bad.get("written", True))

        # Accepts valid canonical project + typed relations, writing managed block cleanly.
        saved = vault_ops.save_note(
            "CM1B Demo Çekim Kararı",
            "CM1B demo çekiminde Google Flow Veo kullanılacak.",
            note_type="decision",
            path="wiki/decisions/CM1B Demo Çekim Kararı.md",
            project="wiki/projects/Cross-Memory One Brain.md",
            relations=[{"verb": "uses", "target": "wiki/concepts/Video Workflow.md"}],
        )
        self.assertTrue(saved.get("written"), saved)
        text = (self.vault / "wiki/decisions/CM1B Demo Çekim Kararı.md").read_text(encoding="utf-8")
        self.assertIn('project: "[[Cross-Memory One Brain]]"', text)
        self.assertIn("<!-- cm1b:relations:start -->", text)
        self.assertIn("- uses [[Video Workflow]]", text)

        # Update with duplicate relation is idempotent (noop).
        upd = vault_ops.update_note(
            "wiki/decisions/CM1B Demo Çekim Kararı.md",
            relations=[{"verb": "uses", "target": "wiki/concepts/Video Workflow.md"}],
            expected_rev=saved["rev"],
        )
        self.assertTrue(upd.get("noop"), upd)

        # vault_health includes additive semantic curation metrics.
        health = vault_ops.vault_health()
        self.assertIn("curation", health)
        cur = health["curation"]
        self.assertGreaterEqual(cur["protected_external"]["count"], 2)
        self.assertIn("Pinlist.md", cur["protected_external"]["sample"])
        self.assertGreaterEqual(cur["due_reviews"]["count"], 1)
        self.assertGreaterEqual(cur["inbox_backlog"]["automatic_notes_isolated"], 2)

    # ── Phase 2: Prepare write, router, external protection & live capture ────

    def test_phase2_pinlist_collision_and_standalone_troubleshooting(self) -> None:
        prep = knowledge_router.prepare_write(
            self.vault,
            "Pinlist masaüstü uygulamasında yeni hatırlatıcı ses seçeneği eklendi.",
            title="Pinlist Hatırlatıcı Sesi",
            note_type="decision",
        )
        protected_paths = {p["path"] for p in prep["protected_targets"]}
        cand_paths = {c["path"] for c in prep["candidates"]}
        self.assertIn("Pinlist.md", protected_paths)
        self.assertNotIn("Pinlist.md", cand_paths)
        self.assertIn("wiki/projects/Pinlist Projesi.md", cand_paths)
        self.assertEqual(prep["recommendation"]["action"], "create")
        self.assertEqual(prep["recommendation"]["parent_path"], "wiki/projects/Pinlist Projesi.md")

        # Standalone troubleshooting note with no matching project is allowed standalone.
        ts_prep = knowledge_router.prepare_write(
            self.vault,
            "Completely unrelated audio codec glitch solved by resetting ALSA.",
            title="ALSA Audio Glitch Fix",
            note_type="troubleshooting",
        )
        self.assertEqual(ts_prep["recommendation"]["reason"], "standalone_troubleshooting_allowed")
        self.assertIsNone(ts_prep["recommendation"]["parent_ref"])

    def test_phase2_archive_maintenance_protects_external_board_and_supports_supersede(self) -> None:
        board_before = (self.vault / "Pinlist.md").read_text(encoding="utf-8")
        records = [
            {"id": 1, "role": "user", "content": "Pinlist bildirim motoru artık yerel WebSocket yerine IPC kullanacak."},
            {"id": 2, "role": "assistant", "content": "Anlaşıldı, Pinlist IPC kararı kaydediliyor."},
        ]
        pack, id_to_path = am._build_vault_catalog(self.vault, records)
        self.assertIn("VAULT CANONICAL NOTES", pack)
        self.assertIn("PROTECTED EXTERNAL-MANAGED", pack)

        # Find the protected board ID (X*) and try forcing LLM update against it -> MUST STAGE, never edit!
        x_id = next(cid for cid, p in id_to_path.items() if p == "Pinlist.md")
        bad_prop = {
            "action": "update", "target": x_id, "project": "",
            "title": "Pinlist IPC Güncellemesi", "type": "decision",
            "summary": "Pinlist bildirimleri IPC kullanacak.",
            "facts": ["Pinlist bildirim motoru IPC kullanacak"],
            "relations": [], "related": [], "aliases": [],
        }
        q = Queue(self.vault)
        outcome, _ = am.apply_proposal(self.vault, q, bad_prop, "2026-12-27", "auto", id_to_path=id_to_path)
        self.assertEqual(outcome, "staged")
        self.assertEqual((self.vault / "Pinlist.md").read_text(encoding="utf-8"), board_before)

        # Supersede an existing decision cleanly.
        dec_id = next((cid for cid, p in id_to_path.items() if p == "wiki/decisions/Pinlist Bildirim Mimarisi.md"), None)
        if dec_id is None:
            id_to_path["C99"] = "wiki/decisions/Pinlist Bildirim Mimarisi.md"
            dec_id = "C99"
        proj_id = next(cid for cid, p in id_to_path.items() if p == "wiki/projects/Pinlist Projesi.md")
        sup_prop = {
            "action": "supersede", "target": dec_id, "project": proj_id,
            "title": "Pinlist IPC Bildirim Kararı", "type": "decision",
            "summary": "Pinlist bildirimleri artık IPC ile gönderilecek.",
            "facts": ["Pinlist bildirim motoru native toast yerine IPC kullanacak"],
            "relations": [{"verb": "uses", "target": proj_id}],
            "related": [], "aliases": [],
        }
        outcome2, created_rel = am.apply_proposal(self.vault, q, sup_prop, "2026-12-27", "auto", id_to_path=id_to_path)
        self.assertEqual(outcome2, "created")
        created_text = (self.vault / created_rel).read_text(encoding="utf-8")
        self.assertIn("supersedes:", created_text)
        self.assertIn("Pinlist Bildirim Mimarisi", created_text)
        self.assertIn("<!-- cm1b:relations:start -->", created_text)

    def test_phase2_live_capture_project_ref_and_measurement_correction(self) -> None:
        # External-managed project_ref is ignored (never links task board as project).
        res_ext = live_capture.capture(
            "Pinlist desktop monitor refresh stays at 120 Hz on battery.",
            "project_fact",
            project_ref="Pinlist.md",
        )
        self.assertEqual(res_ext["status"], "saved", res_ext)
        txt_ext = (self.vault / res_ext["saved"]).read_text(encoding="utf-8")
        self.assertNotIn("project:", txt_ext)

        # Valid canonical project_ref writes `project: "[[Pinlist Projesi]]"` and survives `_correct()`!
        res = live_capture.capture(
            "Pinlist widget cache timeout is set to 45 ms in production.",
            "project_fact",
            project_ref="wiki/projects/Pinlist Projesi.md",
        )
        self.assertEqual(res["status"], "saved", res)
        txt = (self.vault / res["saved"]).read_text(encoding="utf-8")
        self.assertIn('project: "[[Pinlist Projesi]]"', txt)

        corrected = live_capture.capture(
            "Pinlist widget cache timeout is set to 60 ms in production.",
            "project_fact",
            replaces=res["saved"],
            expected_rev=res["rev"],
        )
        self.assertEqual(corrected["status"], "updated", corrected)
        txt2 = (self.vault / res["saved"]).read_text(encoding="utf-8")
        self.assertIn('project: "[[Pinlist Projesi]]"', txt2)
        self.assertIn("60 ms", txt2)

    def test_phase2_bood_person_nickname_never_auto_linked(self) -> None:
        prep = knowledge_router.prepare_write(
            self.vault,
            "bood için yeni sistem ayarlarını tartıştık ama tam isim geçmedi.",
            title="Genel Sohbet Notu",
            note_type="note",
        )
        cand_paths = {c["path"] for c in prep["candidates"]}
        self.assertNotIn("wiki/people/Mert Güngör.md", cand_paths)

    # ── Phase 3: Incremental Wiki Gardener, evidence check, rejection memory & undo ──

    def test_phase3_gardener_plan_apply_stale_rejection_dismiss_and_grouped_undo(self) -> None:
        inv = wiki_gardener.scan_inventory(self.vault, state_root=self.state)
        self.assertGreaterEqual(inv["counts"]["inbox_backlog"], 2)
        self.assertIn("Pinlist.md", inv["protected_external"])
        self.assertGreaterEqual(inv["counts"]["packets"], 1)

        # Deterministic plan finds Pinlist & CM1B Inbox placements without mutating the vault.
        pinlist_inbox = "Inbox/automatic-notes/Pinlist Widget Kısayol Ayarı.md"
        cm1b_inbox = "Inbox/automatic-notes/CM1B Tanıtım Videosu Planı.md"
        orig_pinlist = (self.vault / pinlist_inbox).read_text(encoding="utf-8")
        orig_cm1b = (self.vault / cm1b_inbox).read_text(encoding="utf-8")

        plan = wiki_gardener.plan_garden(self.vault, selection=None, state_root=self.state)
        ops = plan["operations"]
        self.assertGreaterEqual(len(ops), 2, plan)
        op_by_src = {o["source_path"]: o for o in ops}
        self.assertIn(pinlist_inbox, op_by_src)
        self.assertEqual(op_by_src[pinlist_inbox]["target_path"], "wiki/projects/Pinlist Projesi.md")
        self.assertIn(cm1b_inbox, op_by_src)
        self.assertEqual(op_by_src[cm1b_inbox]["target_path"], "wiki/projects/Cross-Memory One Brain.md")
        # Vault untouched during planning!
        self.assertEqual((self.vault / pinlist_inbox).read_text(encoding="utf-8"), orig_pinlist)

        # Astra #9: Stale revision preflight refuses apply when a note changed since planning.
        (self.vault / pinlist_inbox).write_text(orig_pinlist + "\n- Manual edit\n", encoding="utf-8")
        stale_res = wiki_gardener.apply_garden_plan(self.vault, plan["plan_id"], state_root=self.state)
        self.assertTrue(stale_res.get("preflight_failed"))
        self.assertEqual(stale_res["applied"], 0)
        self.assertEqual((self.vault / cm1b_inbox).read_text(encoding="utf-8"), orig_cm1b)

        # Restore Pinlist inbox note and re-plan cleanly.
        (self.vault / pinlist_inbox).write_text(orig_pinlist, encoding="utf-8")
        plan2 = wiki_gardener.plan_garden(self.vault, selection=None, force_rescan=True, state_root=self.state)
        ops2 = {o["source_path"]: o for o in plan2["operations"]}

        # Dismiss the CM1B suggestion -> rejection memory must suppress it on rescan!
        dis = wiki_gardener.dismiss_garden_operation(
            self.vault, plan2["plan_id"], ops2[cm1b_inbox]["op_id"], state_root=self.state,
        )
        self.assertTrue(dis["dismissed"])
        plan_after_dismiss = wiki_gardener.plan_garden(
            self.vault, selection=None, force_rescan=True, dry_run=True, state_root=self.state,
        )
        self.assertNotIn(cm1b_inbox, {o["source_path"] for o in plan_after_dismiss["operations"]})

        # Apply remaining Pinlist op -> verify write -> grouped undo restores exact bytes!
        applied = wiki_gardener.apply_garden_plan(self.vault, plan2["plan_id"], state_root=self.state)
        self.assertEqual(applied["applied"], 1, applied)
        self.assertIsNotNone(applied["batch_id"])
        mutated = (self.vault / pinlist_inbox).read_text(encoding="utf-8")
        self.assertIn('project: "[[Pinlist Projesi]]"', mutated)

        undo_plan = wiki_gardener.undo_garden_batch(self.vault, applied["batch_id"], apply=False, state_root=self.state)
        self.assertEqual(undo_plan["eligible"], 1)
        undone = wiki_gardener.undo_garden_batch(self.vault, applied["batch_id"], apply=True, state_root=self.state)
        self.assertEqual(undone["undone"], 1, undone)
        self.assertEqual((self.vault / pinlist_inbox).read_text(encoding="utf-8"), orig_pinlist)

    def test_phase3_gardener_llm_validator_rejects_hallucinated_evidence_and_external_board(self) -> None:
        sel = ProviderSelection(provider="ollama", model="qwen2.5:7b")

        def fake_reply(_sel, messages, _sid):
            user_data = json.loads(messages[1]["content"])
            s1 = user_data["sources"][0]["id"]
            c1 = user_data["canonical_homes"][0]["id"] if user_data["canonical_homes"] else "C1"
            x1 = user_data["protected_external"][0]["id"] if user_data["protected_external"] else "X1"
            return json.dumps({
                "operations": [
                    # Hallucinated evidence -> must be rejected!
                    {"source": s1, "action": "set_parent", "target": c1, "verb": "part_of",
                     "evidence": "This sentence does not appear anywhere in the note", "rationale": "bad"},
                    # External-managed target -> must be rejected!
                    {"source": s1, "action": "set_parent", "target": x1, "verb": "part_of",
                     "evidence": user_data["sources"][0]["excerpt"][:40], "rationale": "board"},
                ]
            })

        with patch.object(wiki_gardener, "text_reply", side_effect=fake_reply):
            plan = wiki_gardener.plan_garden(self.vault, selection=sel, dry_run=True, state_root=self.state)
        self.assertEqual(plan["operations"], [])
        self.assertGreaterEqual(plan["rejected_count"], 2)

    # ── Phase 4: Workspace bindings, Git worktrees, project context & map ─────

    def test_phase4_bindings_longest_ancestor_worktrees_context_and_map(self) -> None:
        ws_parent = self.root / "code"
        ws_child = ws_parent / "pinlist-app"
        ws_nested_dir = ws_child / "src" / "widgets"
        ws_nested_dir.mkdir(parents=True)

        # Refuses binding to external-managed board!
        with self.assertRaises(ValueError):
            project_bindings.add_binding(self.vault, ws_child, "Pinlist.md", state_root=self.state)

        # Bind parent folder to CM1B and nested folder to Pinlist -> longest ancestor wins!
        b_parent = project_bindings.add_binding(
            self.vault, ws_parent, "wiki/projects/Cross-Memory One Brain.md", state_root=self.state,
        )
        b_child = project_bindings.add_binding(
            self.vault, ws_child, "wiki/projects/Pinlist Projesi.md", state_root=self.state,
        )
        self.assertTrue(b_parent["id"] and b_child["id"])
        # Zero files written inside code folders and zero local paths written inside vault Markdown!
        self.assertEqual(list(ws_child.glob(".*")), [])
        proj_md = (self.vault / "wiki/projects/Pinlist Projesi.md").read_text(encoding="utf-8")
        self.assertNotIn(str(ws_child), proj_md)

        resolved_child = project_bindings.resolve_workspace(self.vault, ws_nested_dir, state_root=self.state)
        self.assertIsNotNone(resolved_child)
        self.assertEqual(resolved_child["project_path"], "wiki/projects/Pinlist Projesi.md")
        resolved_parent = project_bindings.resolve_workspace(self.vault, ws_parent, state_root=self.state)
        self.assertEqual(resolved_parent["project_path"], "wiki/projects/Cross-Memory One Brain.md")

        # Compact project context: includes active decision, rule, protected board, due review; EXCLUDES superseded decision!
        ctx = project_bindings.build_project_context(
            self.vault, workspace=str(ws_nested_dir), max_chars=1500, state_root=self.state,
        )
        self.assertTrue(ctx["bound"])
        self.assertEqual(ctx["project"]["path"], "wiki/projects/Pinlist Projesi.md")
        dec_paths = {d["path"] for d in ctx["active_decisions"]}
        self.assertIn("wiki/decisions/Pinlist Bildirim Mimarisi.md", dec_paths)
        self.assertNotIn("wiki/decisions/Pinlist Eski Bildirim Kararı.md", dec_paths)
        self.assertTrue(any(p["path"] == "wiki/preferences/Pinlist Stil Kuralı.md" for p in ctx["rules_and_preferences"]))
        self.assertTrue(any(b["path"] == "Pinlist.md" and b["read_only"] for b in ctx["protected_boards"]))
        self.assertTrue(any(dr["path"] == "wiki/decisions/Pinlist Bildirim Mimarisi.md" for dr in ctx["due_reviews"]))
        self.assertLessEqual(len(ctx["context_brief"]), 1500)

        # Deterministic managed project map refresh: inserts <!-- cm1b:map:start/end --> without touching prose, idempotent!
        m_res = project_bindings.refresh_project_map(self.vault, "wiki/projects/Pinlist Projesi.md")
        self.assertTrue(m_res.get("written"), m_res)
        updated_proj = (self.vault / "wiki/projects/Pinlist Projesi.md").read_text(encoding="utf-8")
        self.assertIn("## Overview\n- Built with local storage and desktop overlay support.", updated_proj)
        self.assertIn("<!-- cm1b:map:start -->", updated_proj)
        self.assertIn("[[Pinlist Bildirim Mimarisi]]", updated_proj)
        self.assertIn("[[Pinlist Stil Kuralı]]", updated_proj)
        m_res2 = project_bindings.refresh_project_map(self.vault, "wiki/projects/Pinlist Projesi.md")
        self.assertTrue(m_res2.get("noop"))

        # Remove binding cleanly.
        rem = project_bindings.remove_binding(self.vault, b_child["id"], state_root=self.state)
        self.assertEqual(rem["removed"], 1)

    def test_phase4_git_worktree_resolution(self) -> None:
        git = shutil.which("git")
        if not git:
            self.skipTest("git not available")
        repo_dir = self.root / "git-repo"
        wt_dir = self.root / "git-worktree-feature"
        repo_dir.mkdir()
        addr = "test" + chr(64) + "example.invalid"
        env = {**os.environ, "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": addr,
               "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": addr}
        subprocess.run([git, "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True, env=env)
        (repo_dir / "README.md").write_text("hello\n", encoding="utf-8")
        subprocess.run([git, "add", "README.md"], cwd=repo_dir, check=True, capture_output=True, env=env)
        subprocess.run([git, "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True, env=env)
        subprocess.run([git, "worktree", "add", "-b", "feat", str(wt_dir)], cwd=repo_dir, check=True, capture_output=True, env=env)

        rec = project_bindings.add_binding(
            self.vault, repo_dir, "wiki/projects/Cross-Memory One Brain.md", state_root=self.state,
        )
        self.assertIsNotNone(rec["git_common_key"])
        # Sibling Git worktree resolves automatically via git_common_key!
        wt_hit = project_bindings.resolve_workspace(self.vault, wt_dir, state_root=self.state)
        self.assertIsNotNone(wt_hit)
        self.assertEqual(wt_hit["project_path"], "wiki/projects/Cross-Memory One Brain.md")
        self.assertEqual(wt_hit["match_type"], "git_worktree")

        # prepare_write also picks up workspace binding automatically!
        prep = knowledge_router.prepare_write(
            self.vault, "New worktree benchmark note", title="Benchmark Notes",
            workspace=str(wt_dir), state_root=self.state,
        )
        self.assertIsNotNone(prep["project"])
        self.assertEqual(prep["project"]["path"], "wiki/projects/Cross-Memory One Brain.md")
        self.assertEqual(prep["project"]["source"], "workspace_binding")

    def test_mcp_server_exposes_15_tools_and_enforces_closed_schemas(self) -> None:
        prep_json = json.loads(server.obsidian_prepare_write("Pinlist ayarları", title="Pinlist Ayarı"))
        self.assertIn("candidates", prep_json)
        self.assertIn("protected_targets", prep_json)
        ctx_json = json.loads(server.obsidian_project_context(project="wiki/projects/Pinlist Projesi.md"))
        self.assertTrue(ctx_json["bound"])
        self.assertEqual(ctx_json["project"]["path"], "wiki/projects/Pinlist Projesi.md")
        tools = server.mcp._tool_manager.list_tools()
        self.assertEqual(len(tools), 15)
        for tool_name in ("obsidian_prepare_write", "obsidian_project_context", "obsidian_save_note", "obsidian_update_note"):
            tool = server.mcp._tool_manager.get_tool(tool_name)
            self.assertIs(tool.parameters.get("additionalProperties"), False, tool_name)
            with self.assertRaises(Exception):
                tool.fn_metadata.arg_model.model_validate({"unknown_extra_arg": 1})

    # ── Hardening regressions (Astra 6.3 P0 / P1 / P2 audit coverage) ─────────

    def test_hardening_managed_markers_fail_closed_and_yaml_comments_protected(self) -> None:
        # Duplicated/malformed markers must fail closed and NEVER delete intervening user prose.
        malformed = (
            "## Notes\n\n"
            "<!-- cm1b:relations:start -->\n- uses [[Video Workflow]]\n"
            "IMPORTANT USER PROSE BETWEEN BROKEN MARKERS\n"
            "<!-- cm1b:relations:start -->\n<!-- cm1b:relations:end -->\n"
        )
        with self.assertRaises(ValueError):
            knowledge_schema.merge_managed_relations(malformed, [("relates_to", "[[Pinlist Projesi]]")])

        # Markers inside fenced code blocks must be ignored!
        fenced = (
            "## Example\n\n```markdown\n<!-- cm1b:map:start -->\nexample\n<!-- cm1b:map:end -->\n```\n\n"
            "Real prose stays intact.\n"
        )
        updated, changed = knowledge_schema.apply_managed_map(fenced, "<!-- cm1b:map:start -->\n### Related\n- [[Pinlist Projesi]]\n<!-- cm1b:map:end -->")
        self.assertTrue(changed)
        self.assertIn("```markdown\n<!-- cm1b:map:start -->\nexample\n<!-- cm1b:map:end -->\n```", updated)
        self.assertIn("Real prose stays intact.", updated)

        # Inline YAML comment after boolean protection flag must still mark note protected.
        commented_ext = "---\ncm1b_external_managed: true # generated\n---\n\nBody\n"
        self.assertTrue(knowledge_schema.is_external_managed("notes/gen.md", commented_ext))

        # set_fields bypass on save_note/update_note and default external protection on update/replace/move.
        bypass = vault_ops.save_note(
            "Bypass Test", "Attempting set_fields project bypass.",
            set_fields={"project": "[[Pinlist]]"},
        )
        self.assertIn("error", bypass)
        self.assertFalse(bypass.get("written", True))

        upd_board = vault_ops.update_note("Pinlist.md", append="- unauthorized edit")
        self.assertIn("error", upd_board)
        rep_board = vault_ops.replace_text("Pinlist.md", "Fix timer notification", "Hacked")
        self.assertIn("error", rep_board)
        mv_board = vault_ops.move_note("Pinlist.md", "Pinlist Moved.md")
        self.assertIn("error", mv_board)

        # Verbatim evidence check preserves punctuation such as negative signs.
        self.assertFalse(knowledge_schema.verify_evidence_quote("Thermal limit -50 degrees C.", "Thermal limit 50 degrees"))
        self.assertTrue(knowledge_schema.verify_evidence_quote("Thermal limit -50 degrees C.", "Thermal limit -50 degrees"))

    def test_hardening_part_of_cycle_pem_redaction_and_unrelated_supersede(self) -> None:
        # Managed `part_of` reverse edge creates a cycle that MUST be rejected!
        r1 = vault_ops.update_note(
            "wiki/projects/Cross-Memory One Brain.md",
            relations=[{"verb": "part_of", "target": "wiki/projects/Pinlist Projesi.md"}],
        )
        self.assertTrue(r1.get("written"), r1)
        r2 = vault_ops.update_note(
            "wiki/projects/Pinlist Projesi.md",
            project="wiki/projects/Cross-Memory One Brain.md",
        )
        self.assertIn("error", r2)
        self.assertIn("cycle", r2["error"].lower())

        # Complete AND unterminated PEM private keys are redacted completely (zero payload leaked).
        pem_hdr = "-----BEG" + "IN RSA PRIVATE KEY-----"
        pem_ftr = "-----E" + "ND RSA PRIVATE KEY-----"
        pem_body = f"{pem_hdr}\nMIIEowIBAAKCAQEASECRETKEYBODY1234567890\n{pem_ftr}\nSafe text"
        cleaned_pem = knowledge_router.redact_sensitive_text(pem_body)
        self.assertNotIn("SECRETKEYBODY", cleaned_pem)
        self.assertIn("Safe text", cleaned_pem)

        unterm_hdr = "-----BEG" + "IN PRIVATE KEY-----"
        unterm_pem = f"Intro\n{unterm_hdr}\nUNTERMINATEDSECRET99999\nMOREKEYBYTES"
        cleaned_unterm = knowledge_router.redact_sensitive_text(unterm_pem)
        self.assertNotIn("UNTERMINATEDSECRET", cleaned_unterm)
        self.assertNotIn("MOREKEYBYTES", cleaned_unterm)

        # Unrelated supersede proposal MUST stage instead of hiding an unrelated note.
        q = Queue(self.vault)
        unrelated_sup = {
            "action": "supersede", "target": "C1", "project": "",
            "title": "Klima Bakım Takvimi", "type": "decision",
            "summary": "Klima filtresi yılda iki kez temizlenir.",
            "facts": ["Klima filtresi yılda iki kez temizlenir"],
            "relations": [], "related": [], "aliases": [],
        }
        outcome, _ = am.apply_proposal(
            self.vault, q, unrelated_sup, "2026-12-27", "auto",
            id_to_path={"C1": "wiki/decisions/Pinlist Bildirim Mimarisi.md"},
        )
        self.assertEqual(outcome, "staged")

    def test_hardening_multi_note_grouped_undo_with_bookkeeping_and_dry_run_cli(self) -> None:
        # Multi-note grouped apply + undo WITH bookkeeping enabled (both notes share log.md!).
        pinlist_inbox = "Inbox/automatic-notes/Pinlist Widget Kısayol Ayarı.md"
        cm1b_inbox = "Inbox/automatic-notes/CM1B Tanıtım Videosu Planı.md"
        orig_pinlist = (self.vault / pinlist_inbox).read_text(encoding="utf-8")
        orig_cm1b = (self.vault / cm1b_inbox).read_text(encoding="utf-8")
        log_path = self.vault / "log.md"
        orig_log = log_path.read_text(encoding="utf-8") if log_path.exists() else None

        plan = wiki_gardener.plan_garden(self.vault, selection=None, state_root=self.state)
        self.assertGreaterEqual(len(plan["operations"]), 2, plan)

        # CLI --dry-run with --apply and --dismiss MUST NOT mutate vault or plan!
        rc = wiki_gardener.main([
            "--vault", str(self.vault), "--state-root", str(self.state),
            "--apply", plan["plan_id"], "--dry-run",
        ])
        self.assertEqual(rc, 0)
        self.assertEqual((self.vault / pinlist_inbox).read_text(encoding="utf-8"), orig_pinlist)
        self.assertEqual((self.vault / cm1b_inbox).read_text(encoding="utf-8"), orig_cm1b)

        # Apply BOTH operations in one batch (creating two sequential log.md edits!).
        applied = wiki_gardener.apply_garden_plan(self.vault, plan["plan_id"], state_root=self.state)
        self.assertGreaterEqual(applied["applied"], 2, applied)
        self.assertTrue(log_path.is_file())

        # Grouped undo MUST preflight cleanly across shared log.md and restore EVERY file byte-for-byte!
        undo_plan = wiki_gardener.undo_garden_batch(self.vault, applied["batch_id"], apply=False, state_root=self.state)
        self.assertEqual(undo_plan["eligible"], applied["applied"], undo_plan)
        undone = wiki_gardener.undo_garden_batch(self.vault, applied["batch_id"], apply=True, state_root=self.state)
        self.assertEqual(undone["undone"], applied["applied"], undone)
        self.assertEqual((self.vault / pinlist_inbox).read_text(encoding="utf-8"), orig_pinlist)
        self.assertEqual((self.vault / cm1b_inbox).read_text(encoding="utf-8"), orig_cm1b)
        if orig_log is None:
            self.assertFalse(log_path.exists())
        else:
            self.assertEqual(log_path.read_text(encoding="utf-8"), orig_log)

        # Private state inside vault MUST be rejected!
        with self.assertRaises(ValueError):
            wiki_gardener.scan_inventory(self.vault, state_root=self.vault / "bad-state")
        with self.assertRaises(ValueError):
            project_bindings.list_bindings(self.vault, state_root=self.vault / "bad-state")

    def test_hardening_large_project_map_no_truncation_and_obsolete_child_removal(self) -> None:
        # Write a >24,000-char project note (exceeding read_note's 20,000-char page limit) and verify
        # refresh_project_map preserves the entire file without truncation or duplicate blocks!
        big_proj = self.vault / "wiki/projects/Big Project.md"
        big_tail = "TAIL_MARKER_BEYOND_20K_BOUNDARY_INTACT"
        _write(
            big_proj,
            "---\ntitle: Big Project\ntype: project\ndate: 2026-12-01\ntags:\n  - project\nai-first: true\n---\n\n"
            "## For future agent\nLarge project summary.\n\n## Details\n"
            + ("Long paragraph content line for size check.\n" * 600)
            + f"\n{big_tail}\n",
        )
        child = self.vault / "wiki/decisions/Big Decision.md"
        _write(
            child,
            "---\ntitle: Big Decision\ntype: decision\ndate: 2026-12-02\nstatus: active\n"
            "project: \"[[Big Project]]\"\ntags:\n  - decision\nai-first: true\n---\n\n"
            "## For future agent\nActive decision for Big Project.\n",
        )
        vault_ops.invalidate_entity_index()
        res1 = project_bindings.refresh_project_map(self.vault, "wiki/projects/Big Project.md")
        self.assertTrue(res1.get("written"), res1)
        after1 = big_proj.read_text(encoding="utf-8")
        self.assertIn(big_tail, after1)
        self.assertEqual(after1.count("<!-- cm1b:map:start -->"), 1)
        self.assertIn("[[Big Decision]]", after1)

        # Archive the child -> refreshing map MUST NOT perpetuate [[Big Decision]] via generated map links,
        # and MUST cleanly remove the now-empty managed map block!
        _write(
            child,
            "---\ntitle: Big Decision\ntype: decision\ndate: 2026-12-02\nstatus: archived\n"
            "project: \"[[Big Project]]\"\ntags:\n  - decision\nai-first: true\n---\n\n"
            "## For future agent\nArchived decision.\n",
        )
        vault_ops.invalidate_entity_index()
        res2 = project_bindings.refresh_project_map(self.vault, "wiki/projects/Big Project.md")
        self.assertTrue(res2.get("written"), res2)
        after2 = big_proj.read_text(encoding="utf-8")
        self.assertIn(big_tail, after2)
        self.assertNotIn("<!-- cm1b:map:start -->", after2)
        self.assertNotIn("[[Big Decision]]", after2)

    def test_hardening_live_capture_correct_accepts_project_after_related(self) -> None:
        res = live_capture.capture(
            "Cross-Memory One Brain memory budget is 256 MB on desktop.",
            "project_fact",
        )
        self.assertEqual(res["status"], "saved", res)
        # Simulate Wiki Gardener appending `project:` AFTER existing `related:`!
        upd = vault_ops.update_note(
            res["saved"],
            project="wiki/projects/Cross-Memory One Brain.md",
            expected_rev=res["rev"],
        )
        self.assertTrue(upd.get("written"), upd)
        text_mid = (self.vault / res["saved"]).read_text(encoding="utf-8")
        self.assertLess(text_mid.index("related:"), text_mid.index("project:"))

        # Single-measurement _correct() MUST STILL SUCCEED and preserve `project:`!
        corr = live_capture.capture(
            "Cross-Memory One Brain memory budget is 512 MB on desktop.",
            "project_fact",
            replaces=res["saved"],
            expected_rev=upd["rev"],
        )
        self.assertEqual(corr["status"], "updated", corr)
        text_final = (self.vault / res["saved"]).read_text(encoding="utf-8")
        self.assertIn("512 MB", text_final)
        self.assertIn('project: "[[Cross-Memory One Brain]]"', text_final)

    def test_hardening_mid_batch_failure_rollback_same_note_chain_and_closed_mcp_schemas(self) -> None:
        from pydantic import ValidationError

        # 1. Verify closed top-level schemas (`extra="forbid"`) reject unknown kwargs on the new MCP tools.
        for tool_name, valid_args in (
            ("obsidian_prepare_write", {"text": "Pinlist ayarları", "title": "Pinlist Ayarı"}),
            ("obsidian_project_context", {"project": "wiki/projects/Pinlist Projesi.md"}),
        ):
            tool = server.mcp._tool_manager.get_tool(tool_name)
            self.assertIsNotNone(tool)
            self.assertEqual(tool.parameters.get("additionalProperties"), False, tool_name)
            with self.assertRaises(ValidationError):
                tool.fn_metadata.arg_model.model_validate({**valid_args, "unexpected_kwarg": "bad"})

        # 2. Mid-batch failure automatically rolls back earlier writes cleanly!
        pinlist_inbox = "Inbox/automatic-notes/Pinlist Widget Kısayol Ayarı.md"
        cm1b_inbox = "Inbox/automatic-notes/CM1B Tanıtım Videosu Planı.md"
        orig_pinlist = (self.vault / pinlist_inbox).read_text(encoding="utf-8")
        orig_cm1b = (self.vault / cm1b_inbox).read_text(encoding="utf-8")
        log_path = self.vault / "log.md"
        orig_log = log_path.read_text(encoding="utf-8") if log_path.exists() else None

        plan = wiki_gardener.plan_garden(self.vault, selection=None, state_root=self.state)
        self.assertGreaterEqual(len(plan["operations"]), 2, plan)

        real_update = vault_ops.update_note
        calls = {"n": 0}

        def fail_on_second(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                return {"error": "simulated mid-batch I/O failure", "written": False}
            return real_update(*args, **kwargs)

        with patch.object(vault_ops, "update_note", side_effect=fail_on_second):
            mid_res = wiki_gardener.apply_garden_plan(self.vault, plan["plan_id"], state_root=self.state)
        self.assertEqual(mid_res["applied"], 0, mid_res)
        self.assertEqual(mid_res["rolled_back"], 1, mid_res)
        self.assertFalse(mid_res.get("rollback_errors"), mid_res)
        self.assertEqual((self.vault / pinlist_inbox).read_text(encoding="utf-8"), orig_pinlist)
        self.assertEqual((self.vault / cm1b_inbox).read_text(encoding="utf-8"), orig_cm1b)
        if orig_log is None:
            self.assertFalse(log_path.exists())
        else:
            self.assertEqual(log_path.read_text(encoding="utf-8"), orig_log)

        # 3. Same-note chained operations (set_parent + add_relation on CM1B Tanıtım Videosu Planı)
        # apply cleanly and roll back byte-for-byte via grouped undo!
        cm1b_note = vault_ops.read_note(cm1b_inbox)
        cm1b_proj = vault_ops.read_note("wiki/projects/Cross-Memory One Brain.md")
        vid_conc = vault_ops.read_note("wiki/concepts/Video Workflow.md")
        custom_plan_id = "garden-chain-test"
        gdir = wiki_gardener._gardener_dir(self.vault, self.state)
        plans_path = gdir / "garden-plans.json"
        store = wiki_gardener._load_json(plans_path, {"version": 1, "plans": []})
        store["plans"].insert(0, {
            "plan_id": custom_plan_id,
            "vault": str(self.vault),
            "status": "pending",
            "operations": [
                {
                    "op_id": "op-chain-1", "status": "pending", "action": "set_parent",
                    "source_path": cm1b_inbox, "source_rev": cm1b_note["rev"],
                    "target_path": "wiki/projects/Cross-Memory One Brain.md", "target_rev": cm1b_proj["rev"],
                    "verb": "part_of", "evidence": "CM1B demo kaydı",
                },
                {
                    "op_id": "op-chain-2", "status": "pending", "action": "add_relation",
                    "source_path": cm1b_inbox, "source_rev": cm1b_note["rev"],
                    "target_path": "wiki/concepts/Video Workflow.md", "target_rev": vid_conc["rev"],
                    "verb": "uses", "evidence": "Video Workflow",
                },
            ],
        })
        wiki_gardener._save_json(plans_path, store)

        chain_apply = wiki_gardener.apply_garden_plan(self.vault, custom_plan_id, state_root=self.state)
        self.assertEqual(chain_apply["applied"], 2, chain_apply)
        chained_text = (self.vault / cm1b_inbox).read_text(encoding="utf-8")
        self.assertIn('project: "[[Cross-Memory One Brain]]"', chained_text)
        self.assertIn("- uses [[Video Workflow]]", chained_text)

        chain_undo = wiki_gardener.undo_garden_batch(self.vault, chain_apply["batch_id"], apply=True, state_root=self.state)
        self.assertEqual(chain_undo["undone"], 2, chain_undo)
        self.assertEqual((self.vault / cm1b_inbox).read_text(encoding="utf-8"), orig_cm1b)

    def test_hardening_noncanonical_cycle_raw_append_pem_redact_and_dismiss_preflight(self) -> None:
        # 1. Non-canonical `./` path self-cycle and raw append/replace_text cycle guards.
        self_cycle = vault_ops.update_note(
            "./wiki/projects/Pinlist Projesi.md",
            project="wiki/projects/Pinlist Projesi.md",
        )
        self.assertIn("error", self_cycle)
        self.assertIn("cycle", self_cycle["error"].lower())

        raw_append_cycle = vault_ops.update_note(
            "wiki/projects/Pinlist Projesi.md",
            append="<!-- cm1b:relations:start -->\n- part_of [[Pinlist Projesi]]\n<!-- cm1b:relations:end -->",
        )
        self.assertIn("error", raw_append_cycle)
        self.assertIn("cycle", raw_append_cycle["error"].lower())

        raw_replace_cycle = vault_ops.replace_text(
            "wiki/projects/Pinlist Projesi.md",
            "## Overview",
            "## Overview\n<!-- cm1b:relations:start -->\n- part_of [[Pinlist Projesi]]\n<!-- cm1b:relations:end -->",
        )
        self.assertIn("error", raw_replace_cycle)
        self.assertIn("cycle", raw_replace_cycle["error"].lower())

        # 2. archive_maintenance.redact_text fully strips unterminated multi-line PEM payloads.
        unterm_hdr = "-----BEG" + "IN PRIVATE KEY-----"
        unterm_pem = f"Prefix\n{unterm_hdr}\nLINE1SECRETKEYBODY\nLINE2SECRETKEYBODY"
        redacted, redacted_count = am.redact_text(unterm_pem)
        self.assertGreaterEqual(redacted_count, 1)
        self.assertNotIn("LINE1SECRETKEYBODY", redacted)
        self.assertNotIn("LINE2SECRETKEYBODY", redacted)
        self.assertIn("Prefix", redacted)

        # 3. Dismissed operation cannot be applied via an older saved plan, and strict JSON schema rejects bad types.
        p1 = wiki_gardener.plan_garden(self.vault, selection=None, force_rescan=True, state_root=self.state)
        p2 = wiki_gardener.plan_garden(self.vault, selection=None, force_rescan=True, state_root=self.state)
        self.assertTrue(p1["operations"] and p2["operations"])
        target_op = p2["operations"][0]
        dis = wiki_gardener.dismiss_garden_operation(
            self.vault, p2["plan_id"], target_op["op_id"], state_root=self.state,
        )
        self.assertTrue(dis["dismissed"])
        older_op_id = next(
            o["op_id"] for o in p1["operations"]
            if o["source_path"] == target_op["source_path"] and o["target_path"] == target_op["target_path"]
        )
        blocked = wiki_gardener.apply_garden_plan(
            self.vault, p1["plan_id"], op_ids=[older_op_id], state_root=self.state,
        )
        self.assertTrue(blocked.get("preflight_failed"), blocked)
        self.assertEqual(blocked["applied"], 0)
        self.assertTrue(any("dismissed" in str(e).lower() for e in blocked["errors"]), blocked)

        bad_json = self.state / "bad-schema.json"
        bad_json.write_text('{"version": 1, "plans": {"not": "a list"}}', encoding="utf-8")
        with self.assertRaises(ValueError):
            wiki_gardener._load_json(bad_json, {"version": 1, "plans": []}, strict=True, schema={"plans": list})


class GraphIntegrityTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="cm1b-graph-")
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name).resolve() / "vault"
        self.vault.mkdir()
        self.state = self.vault.parent / "state"
        for context in (vault_ops.bind_vault(self.vault),
                        patch.object(vault_ops, "cm1b_state_root", return_value=self.state),
                        patch.dict(os.environ, {"LOCALAPPDATA": str(self.vault.parent), "OBSIDIAN_BOOKKEEPING": "0"})):
            context.__enter__()
            self.addCleanup(context.__exit__, None, None, None)
        self.addCleanup(vault_ops.invalidate_entity_index)
        self.home = self.put("wiki/projects/Alpha.MD", "type: project\naliases: [First Home]")

    def put(self, path, fields, body="Body"):
        _write(self.vault / path, f"---\n{fields}\n---\n\n{body}\n")
        return path

    def active(self):
        ctx = project_bindings.build_project_context(self.vault, project=self.home, state_root=self.state)
        return {row["path"] for row in ctx["active_decisions"]}

    def test_raw_edges_rejected_by_all_writers_before_any_effect(self):
        self.put("Pinlist.md", "kanban-plugin: board")
        self.put("Profile.md", "kind: person\ntype: note")
        self.put("Dormant.md", "type: project\nstatus: retired")
        source = self.put("Entry.md", "type: decision")
        original = (self.vault / source).read_bytes()
        for edge in ("part_of [[Pinlist]]", "part_of [[Missing]]", "part_of [[Profile]]",
                     "part_of [[Dormant]]", "supersedes [[Pinlist]]", "supersedes [[Missing]]",
                     "supersedes [[Profile]]"):
            with self.subTest(edge=edge):
                body = "New information.\n\n- " + edge
                results = [
                    vault_ops.save_note("Next", body, path="Next.md", note_type="decision", allow_duplicate=True),
                    vault_ops.update_note(source, append=body),
                    vault_ops.replace_text(source, "Body", body),
                ]
                for result in results:
                    self.assertIn("error", result)
                    self.assertFalse(result.get("written"), result)
                self.assertFalse((self.vault / "Next.md").exists())
                self.assertEqual((self.vault / source).read_bytes(), original)
                broken = self.put("Prior.md", "type: decision", body)
                self.assertIn("error", vault_ops.move_note(broken, "Moved.md"))
                self.assertTrue((self.vault / broken).exists())
                self.assertFalse((self.vault / "Moved.md").exists())
        self.assertIn("error", vault_ops.update_note(source, project=self.home, set_fields={"type": "log"}))
        self.assertIn("error", vault_ops.replace_text(source, "type: decision", "type: decision\nparent: Profile"))

    def test_source_aware_multihop_and_multi_parent_cycle(self):
        self.put("wiki/projects/Other.md", "type: project")
        mid = self.put("wiki/projects/Middle.md", "type: project\nparent: Other",
                       "- part_of [[./Leaf|leaf]]")
        for field in ('parent: "[[./Alpha]]"', 'project: "[[../projects/Alpha#Overview|home]]"',
                      'parent: "[[projects/Alpha]]"', "parent: Alpha", "parent: First Home",
                      "parent:\n  - Other\n  - '[[Alpha]]'", 'parent: ["Other", "First Home"]'):
            with self.subTest(field=field):
                leaf = self.put("wiki/projects/Leaf.md", "type: project\n" + field)
                index = vault_ops.build_entity_index(self.vault)
                self.assertIn(self.home, index["parent_graph"][leaf])
                self.assertEqual(len(index["parent_graph"][mid]), 2)
                result = vault_ops.update_note(self.home, project="./Middle")
                self.assertIn("cycle", result["error"])
                self.assertIn("cycle", vault_ops.update_note(self.home, append="- part_of [[Middle]]")["error"])

    def test_new_note_and_rename_revalidate_inbound_edges(self):
        self.put("Beta.md", "type: project\nparent: Gamma")
        res = vault_ops.save_note("Gamma", "Release file", path="Gamma.md", project="Beta",
                                  allow_duplicate=True, note_type="project")
        self.assertIn("cycle", res["error"])
        self.assertFalse((self.vault / "Gamma.md").exists())
        child = self.put("wiki/projects/Child.md", "type: decision\nparent: '[[./Alpha]]'")
        moved = vault_ops.move_note(child, "wiki/decisions/Child.md")
        self.assertNotIn("error", moved)
        self.assertIn("[[wiki/projects/Alpha]]", (self.vault / moved["destination"]).read_text(encoding="utf-8"))
        self.assertIn("error", vault_ops.update_note(self.home, set_fields={"type": "person"}))
        self.assertIn("error", vault_ops.save_note("Alpha", "Other source", path="other/Alpha.md",
                                                  note_type="project", allow_duplicate=True,
                                                  set_fields={"parent": "Alpha"}))

    def test_uncertain_ancestry_blocks_only_dependent_ownership(self):
        broken = self.put("Fork.md", "type: project\nparent: Missing")
        self.put("Branch.md", "type: project\nparent: Fork")
        self.assertIn("error", vault_ops.update_note(self.home, project="Branch"))
        result = vault_ops.save_note("Independent", "Unrelated decision", note_type="decision",
                                     path="Independent.md", project=self.home)
        self.assertTrue(result["written"], result)
        self.assertTrue(vault_ops.update_note(broken, set_fields={"parent": "Alpha"})["written"])
        self.assertIn("cycle", vault_ops.update_note(self.home, project="Branch")["error"])

    def test_successor_approval_and_router_evidence(self):
        old = self.put("Previous Route.md", "type: decision\nproject: Alpha")
        candidate = vault_ops.save_note(
            "Next Route", "Replace Previous Route after approval.\n\n- supersedes [[Previous Route]]",
            note_type="decision", path="New.md", project=self.home,
            set_fields={"status": "proposed"}, allow_duplicate=True,
        )
        self.assertTrue(candidate["written"], candidate)
        self.assertEqual(self.active(), {old})
        result = vault_ops.update_note("New.md", set_fields={"status": "active"}, expected_rev=candidate["rev"])
        self.assertTrue(result["written"], result)
        self.assertEqual(self.active(), {"New.md"})
        source = self.put("Review.md", "type: decision", "Unrelated work for next month.")
        verdict = knowledge_router.validate_routing_proposal(
            self.vault, {"action": "supersede", "target": "C1", "evidence": "Unrelated work for next month."},
            {"C1": {"path": "New.md", "role": "decision"}}, "Unrelated work for next month.",
            source_rel=source, source_role="decision", require_evidence=True,
        )
        self.assertIn("supersession_evidence_missing_target", verdict["errors"])

    def test_conflicts_do_not_erase_active_decisions(self):
        fields = "type: decision\nproject: Alpha\nstatus: active"
        a = self.put("A.md", fields + "\nsupersedes: B")
        b = self.put("B.md", fields, "- supersedes [[A]]")
        self.assertEqual(self.active(), {a, b})
        conflicts = vault_ops.vault_health()["curation"]["supersession_conflicts"]
        self.assertEqual(conflicts["count"], 2)
        self.assertEqual({issue["reason"] for issue in conflicts["sample"]}, {"supersession cycle"})
        self.put(a, fields)
        self.assertEqual(self.active(), {b})
        self.assertIn("cycle", vault_ops.update_note(a, relations=[{"verb": "supersedes", "target": b}])["error"])
        self.assertIn("cycle", vault_ops.replace_text(a, "Body", "- supersedes [[B]]")["error"])
        self.assertIn("self", vault_ops.update_note(a, append="- supersedes [[A]]")["error"])
        self.put(b, fields + "\nsupersedes: B")
        self.assertEqual(self.active(), {a, b})
        self.assertEqual(vault_ops.vault_health()["curation"]["supersession_conflicts"]["count"], 1)
        other = self.put("elsewhere/A.md", fields)
        self.put(b, fields + "\nsupersedes: '[[A]]'")
        self.assertEqual(self.active(), {a, other, b})
        self.assertIn("ambiguous", vault_ops.vault_health()["curation"]["supersession_conflicts"]["sample"][0]["reason"])
        self.assertIn("error", vault_ops.update_note(other, set_fields={"supersedes": "A"}))

    def test_successor_must_be_active_across_all_readers(self):
        fields = "type: decision\nproject: Alpha\nreview_at: 2001-01-01"
        old = self.put("Old.md", fields)
        for status in ("retired", "merged", "deprecated", "done", "proposed", "draft", "archived",
                       "superseded", "rejected", "declined", "pending-review", "unknown", "active"):
            with self.subTest(status=status):
                new = self.put("New.md", fields + f"\nstatus: {status}\nsupersedes: '[[Old]]'")
                active = new if status == "active" else old
                self.assertEqual(self.active(), {active})
                idx = vault_ops.build_entity_index(self.vault)
                for rel in (old, new):
                    card = knowledge_router._note_metadata_card(self.vault, rel, source_role="note",
                                                                eidx=idx, match_reasons=[])
                    self.assertEqual(card["can_update"], rel == active)
                health = vault_ops.vault_health()["curation"]
                self.assertEqual([row["path"] for row in health["due_reviews"]["sample"]], [active])
                inv = wiki_gardener.scan_inventory(self.vault, state_root=self.state)
                self.assertEqual([row["path"] for row in inv["due_reviews"]], [active])
        self.put("Third.md", fields + "\nsupersedes: Old")
        self.assertIn(old, self.active())
        self.assertTrue(vault_ops.vault_health()["curation"]["supersession_conflicts"]["count"])

    def test_ownership_requires_resolved_compatible_home(self):
        self.put("Board.md", "type: dashboard")
        self.put("Person.md", "kind: person\ntype: note")
        self.put("Peer.md", "type: decision", "See [[Alpha]]")
        self.put("Unknown.md", "type: decision\nproject: No Such Project")
        self.put("Invalid.md", "type: decision\nparent: Person")
        self.put("External.md", "type: decision\nproject: Board")
        self.put("Valid.md", "type: decision", "- part_of [[First Home]]")
        self.put("Second.md", "type: decision\nparent:\n  - Alpha")
        cur = vault_ops.vault_health()["curation"]
        self.assertEqual(cur["decisions"]["total"], 6)
        self.assertEqual(cur["decisions"]["owned"], 2)
        self.assertEqual(cur["unresolved_structural_links"]["count"], 1)
        self.assertEqual(cur["unresolved_structural_links"]["sample"][0]["source"], "Unknown.md")
        self.assertEqual(wiki_gardener.scan_inventory(self.vault, state_root=self.state)["counts"]["unowned_decisions"], 4)

    def test_protection_headers_destinations_and_bookkeeping(self):
        for header in ('"cm1b_external_managed": true', "cm1b_external_managed:", "kanban-plugin:",
                       "kanban-plugin:\n  style: board", "kind: note\ntype: dashboard",
                       "'generated': &flag false", "cm1b_external_managed: true\ncm1b_external_managed: false",
                       'type: ["dashboard"]', '{"cm1b_external_managed": true}'):
            with self.subTest(header=header):
                path = self.put("Board.md", header)
                self.assertIn("error", vault_ops.update_note(path, append="unauthorized"))
                self.assertIn("error", vault_ops.replace_text(path, "Body", "unauthorized"))
                self.assertIn("error", vault_ops.move_note(path, "Elsewhere.md"))
        self.assertFalse(knowledge_schema.is_external_managed("ok.md", "---\ncm1b_external_managed: false # ok\n---\n"))
        for path in ("boards/New.md", "DASHBOARDS/New.md"):
            self.assertIn("error", vault_ops.save_note("New", "Body", path=path))
            self.assertIn("error", vault_ops.move_note(self.home, path))
            self.assertFalse((self.vault / path).exists())
        self.assertIn("error", vault_ops.update_note(self.home, set_fields={"generated": "true"}))
        for path in ("index.md", "log.md"):
            self.put(path, "generated: true", "Keep this")
        with self.assertRaises(ValueError):
            vault_ops._add_index_entry(self.vault, self.home, "summary")
        with self.assertRaises(ValueError):
            vault_ops._append_log_line(self.vault, "test", "description")
        for path in ("index.md", "log.md"):
            self.assertTrue((self.vault / path).read_text(encoding="utf-8").endswith("Keep this\n"))

    def test_private_protection_settings_invalidate_cached_graph(self):
        self.assertIn(self.home, vault_ops.build_entity_index(self.vault)["by_path"])
        settings = vault_ops.protection_path(self.vault)
        self.assertFalse(settings.is_relative_to(self.vault))
        _write(settings, json.dumps({"protected_folders": ["Custom/"], "protected_documents": [self.home]}))
        self.assertNotIn(self.home, vault_ops.build_entity_index(self.vault)["by_path"])
        self.assertIn("error", vault_ops.update_note(self.home, append="edit"))
        self.assertIn("error", vault_ops.save_note("Test", "Unique body", path="custom/private.md"))
        self.assertIn("error", vault_ops.save_note("Test", "Unique body", project=self.home))
        _write(settings, "{")
        self.assertIn("error", vault_ops.save_note("Test", "Unique body", path="Test.md"))

    def test_schema_role_eligibility_and_uppercase_extension(self):
        person = self.put("wiki/concepts/CamelCase.md", "kind: person\ntype: note")
        area = self.put("wiki/areas/Studio Space.MD", "type: area")
        pref = self.put("wiki/preferences/UI Layout.md", "type: preference")
        idx = vault_ops.build_entity_index(self.vault)
        self.assertTrue(idx["by_path"][person]["is_person"])
        self.assertFalse(any(r["path"] == person and r["persistable"] for r in
                             vault_ops.discover_related_notes(self.vault, "Overview", "CamelCase needs attention.")))
        self.assertIn(area, idx["by_path"])
        self.assertIn(pref, idx["by_path"])
        self.assertIn(area, {row["path"] for row in project_context.canonical_project_choices(self.vault)})

    def test_fence_aware_managed_sections_and_legacy_relations(self):
        ks = knowledge_schema
        fence = "~" * 4
        code = fence + "md\n~~~\n" + chr(96) * 3 + "\n## Fake\n- supersedes [[Ghost]]\n"
        for change in (lambda text: ks.merge_managed_relations(text, [("uses", "[[Alpha]]")]),
                       lambda text: ks.apply_managed_map(text, ks.render_managed_map([("note", "[[Alpha]]")]))):
            for text in (code, "\n".join((ks.MAP_START, ks.RELATIONS_START, ks.RELATIONS_END, ks.MAP_END)),
                         "\n".join((ks.RELATIONS_START, ks.MAP_START, ks.MAP_END, ks.RELATIONS_END))):
                with self.assertRaises(ValueError):
                    change(text)
        path = self.put("Unclosed.md", "type: note", code)
        self.assertIn("error", vault_ops.update_note(path, append="more"))
        body = code + fence + "~\n## Bağlantılar\n- applies_to [[Alpha]]\n- fixes [[Beta]]"
        self.assertEqual(ks.extract_headings(body), ["Bağlantılar"])
        merged, count = ks.merge_managed_relations(body, [("depends_on", "[[Alpha]]"), ("derived_from", "[[Beta]]")])
        self.assertEqual(count, 2)
        self.assertNotIn("## Related", merged)
        self.assertEqual([v for v, _ in ks.parse_relations(merged)], ["applies_to", "fixes", "depends_on", "derived_from"])

    def test_closed_mcp_relations_and_review_action(self):
        from pydantic import ValidationError
        self.assertIs(knowledge_router.vault_ops, vault_ops)
        self.assertIs(project_bindings.vault_ops, vault_ops)
        prep = knowledge_router.prepare_write(self.vault, "Alpha work")
        self.assertIn("review", prep["available_actions"])
        self.assertTrue(knowledge_router.validate_routing_proposal(self.vault, {"action": "review"}, {}, "")["ok"])
        for name, kwargs in (("obsidian_save_note", {"title": "Plan", "content": "New entry"}),
                             ("obsidian_update_note", {"path": self.home})):
            tool = server.mcp._tool_manager.get_tool(name)
            schema = tool.parameters["$defs"]["Relation"]
            self.assertFalse(schema["additionalProperties"])
            self.assertEqual(schema["properties"]["verb"]["enum"], prep["allowed_relation_verbs"])
            self.assertEqual(set(schema["required"]), {"verb", "target"})
            for item in ({"verb": "uses"}, {"target": "Alpha"}, {"verb": "fixes", "target": "Alpha"},
                         {"verb": "uses", "target": "Alpha", "extra": True}):
                with self.assertRaises(ValidationError):
                    tool.fn_metadata.arg_model.model_validate({**kwargs, "relations": [item]})

        result = json.loads(server.obsidian_save_note(
            "Recipe", "Use a verified input.", path="Recipe.md",
            relations=[server.Relation(verb="derived_from", target=self.home)]))
        self.assertTrue(result["written"], result)
        self.assertIn("- derived_from [[Alpha]]", (self.vault / "Recipe.md").read_text(encoding="utf-8"))
        result = vault_ops.replace_text("Recipe.md", "derived_from", "unsupported")
        self.assertIn("invalid relation verb", result["error"])
        self.assertIn("error", vault_ops.update_note("Recipe.md", append="- part_of [[Alpha]], [[Missing]]"))
        self.assertIn("error", vault_ops.update_note("Recipe.md", append="- part_of [[Missing]] <!-- imported -->"))

    def test_edit_preserves_bom_crlf_and_normalized_revision(self):
        path = self.vault / "Encoded.md"
        path.write_bytes(b"\xef\xbb\xbfOriginal\r\n")
        update = vault_ops.update_note(path.name, append="Extra")
        replace = vault_ops.replace_text(path.name, "Extra", "Final", expected_rev=update["rev"])
        self.assertEqual(replace["rev"], vault_ops.read_note(path.name)["rev"])
        data = path.read_bytes()
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))


class Stage2GroundingAndRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory(prefix="cm1b-stage2-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.vault = self.root / "vault"
        self.state = self.root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        _build_realistic_vault(self.vault)
        self._env = patch.dict(
            os.environ,
            {
                "OBSIDIAN_VAULT_PATH": str(self.vault),
                "OBSIDIAN_LIVE_CAPTURE": "1",
                "OBSIDIAN_SEARCH_SEMANTIC": "0",
            },
        )
        self._env.start()
        self.addCleanup(self._env.stop)
        vault_ops.invalidate_entity_index()

    def test_h4_negation_contradiction_cross_project_merge_and_unknown_target_staging(self) -> None:
        # 1. Polarity/negation reversal MUST be rejected instead of auto-committed!
        records = [{"id": 1, "role": "user", "content": "Please do not release Pinlist tomorrow."}]
        valid, reasons = am.validate_proposals([
            {"title": "Pinlist Release", "type": "decision", "summary": "Release timing",
             "facts": ["Pinlist will ship tomorrow"]},
        ], records)
        self.assertEqual(valid, [])
        self.assertIn("polarity_contradiction", reasons)

        # 2. Same-title proposals across DIFFERENT projects must NOT merge together!
        records2 = [{"id": 1, "role": "user", "content": (
            "Pinlist release schedule targets Friday morning. "
            "CM1B release schedule targets Monday evening."
        )}]
        valid2, _ = am.validate_proposals([
            {"action": "create", "project": "P1", "title": "Release schedule", "type": "note",
             "summary": "Pinlist schedule", "facts": ["Pinlist release schedule targets Friday morning"]},
            {"action": "create", "project": "P2", "title": "Release schedule", "type": "note",
             "summary": "CM1B schedule", "facts": ["CM1B release schedule targets Monday evening"]},
        ], records2)
        self.assertEqual(len(valid2), 2)
        self.assertEqual({p["project"] for p in valid2}, {"P1", "P2"})

        # 3. Unknown target ID (e.g. C99) on update MUST stage, NEVER fall back to create!
        q = Queue(self.vault, root=self.state)
        unknown_prop = {
            "action": "update", "target": "C99", "project": "P1",
            "title": "Brand New Unrelated Title", "type": "decision",
            "summary": "Unknown target test",
            "facts": ["Pinlist uses SQLite WAL mode for local persistence"],
            "relations": [], "related": [], "aliases": [],
        }
        outcome, _ = am.apply_proposal(
            self.vault, q, unknown_prop, "2026-12-27", "auto",
            id_to_path={"P1": "wiki/projects/Pinlist Projesi.md"},
        )
        self.assertEqual(outcome, "staged")
        # M10: Staged draft preserves structured routing metadata!
        drafts = list(q.read()["drafts"].values())
        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0]["source"]["routing"]["project"], "wiki/projects/Pinlist Projesi.md")

    def test_m9_m11_archive_update_preserves_ownership_and_supersede_pins_target_rev(self) -> None:
        q = Queue(self.vault, root=self.state)
        # M9: Updating an isolated Inbox note with a validated project attaches the project too!
        iso_path = "Inbox/automatic-notes/Pinlist Widget Kısayol Ayarı.md"
        prop_upd = {
            "action": "update", "target": "N1", "project": "P1",
            "title": "Pinlist Widget Kısayol Ayarı", "type": "note",
            "summary": "Shortcut details",
            "facts": ["Pinlist widget hotkey supports Ctrl+Alt+P customization"],
            "relations": [], "related": [], "aliases": [],
        }
        outcome, target = am.apply_proposal(
            self.vault, q, prop_upd, "2026-12-27", "auto",
            id_to_path={"N1": iso_path, "P1": "wiki/projects/Pinlist Projesi.md"},
        )
        self.assertEqual(outcome, "updated")
        self.assertEqual(target, iso_path)
        updated_txt = (self.vault / iso_path).read_text(encoding="utf-8")
        self.assertIn('project: "[[Pinlist Projesi]]"', updated_txt)

        # M11: Supersede with stale pinned target rev MUST stage instead of silently superseding!
        dec_path = "wiki/decisions/Pinlist Bildirim Mimarisi.md"
        sup_prop = {
            "action": "supersede", "target": "D1", "project": "P1",
            "title": "Pinlist Bildirim Mimarisi v2", "type": "decision",
            "summary": "New notification bus",
            "facts": ["Pinlist Bildirim Mimarisi moves from named pipe IPC to WebSocket"],
            "relations": [], "related": [], "aliases": [],
        }
        sup_outcome, _ = am.apply_proposal(
            self.vault, q, sup_prop, "2026-12-27", "auto",
            id_to_path={"D1": dec_path, "P1": "wiki/projects/Pinlist Projesi.md"},
            candidate_revs={dec_path: "000000000000"},
        )
        self.assertEqual(sup_outcome, "staged")

    def test_m5_m6_m17_mention_separation_captured_decisions_and_post_updated_project_correction(self) -> None:
        # M5: Decision owned by Orion that incidentally mentions [[Pinlist Projesi]] must NOT pollute Pinlist active decisions!
        _write(
            self.vault / "wiki/projects/Orion Tools.md",
            "---\ntitle: Orion Tools\ntype: project\ndate: 2026-12-01\ntags:\n  - project\nai-first: true\n---\n\n"
            "## For future agent\nOrion CLI toolset.\n",
        )
        _write(
            self.vault / "wiki/decisions/Orion Polling Decision.md",
            "---\ntitle: Orion Polling Decision\ntype: decision\ndate: 2026-12-10\nstatus: active\n"
            "project: \"[[Orion Tools]]\"\ntags:\n  - decision\nai-first: true\n---\n\n"
            "## For future agent\nOrion uses polling instead of the IPC style seen in [[Pinlist Projesi]].\n",
        )
        # M6: Live-captured decision attached to Pinlist surfaces in `recent_captured_decisions`!
        cap = live_capture.capture(
            "Pinlist notification timeout is fixed at 250 ms for toast popups.",
            "decision",
            project_ref="wiki/projects/Pinlist Projesi.md",
        )
        self.assertEqual(cap["status"], "saved", cap)
        vault_ops.invalidate_entity_index()
        ctx = project_bindings.build_project_context(
            self.vault, project="wiki/projects/Pinlist Projesi.md", state_root=self.state,
        )
        active_paths = {d["path"] for d in ctx["active_decisions"]}
        captured_paths = {d["path"] for d in ctx["recent_captured_decisions"]}
        self.assertNotIn("wiki/decisions/Orion Polling Decision.md", active_paths)
        self.assertIn(cap["saved"], captured_paths)
        self.assertNotIn(cap["saved"], active_paths)
        self.assertIn("Recently captured decisions", ctx["context_brief"])

        # M17: First measurement correction adds `updated:`, then Gardener appends `project:` AFTER `updated:`,
        # and a SECOND measurement correction MUST STILL SUCCEED!
        cap2 = live_capture.capture(
            "Cross-Memory One Brain desktop cache uses 128 MB RAM.",
            "project_fact",
        )
        self.assertEqual(cap2["status"], "saved", cap2)
        corr1 = live_capture.capture(
            "Cross-Memory One Brain desktop cache uses 256 MB RAM.",
            "project_fact",
            replaces=cap2["saved"],
            expected_rev=cap2["rev"],
        )
        self.assertEqual(corr1["status"], "updated", corr1)
        upd = vault_ops.update_note(
            cap2["saved"],
            project="wiki/projects/Cross-Memory One Brain.md",
            expected_rev=corr1["rev"],
        )
        self.assertTrue(upd.get("written"), upd)
        text_after_gardener = (self.vault / cap2["saved"]).read_text(encoding="utf-8")
        self.assertLess(text_after_gardener.index("updated:"), text_after_gardener.index("project:"))
        corr2 = live_capture.capture(
            "Cross-Memory One Brain desktop cache uses 512 MB RAM.",
            "project_fact",
            replaces=cap2["saved"],
            expected_rev=upd["rev"],
        )
        self.assertEqual(corr2["status"], "updated", corr2)
        final_txt = (self.vault / cap2["saved"]).read_text(encoding="utf-8")
        self.assertIn("512 MB", final_txt)
        self.assertIn('project: "[[Cross-Memory One Brain]]"', final_txt)

    def test_h5_h6_m1_large_note_gardener_and_resumable_session_undo_recovery(self) -> None:
        # M1: >33 KB note is scanned without truncation and rev matches full file.
        huge_inbox = "Inbox/automatic-notes/CM1B Huge Architecture Dump.md"
        _write(
            self.vault / huge_inbox,
            "---\ntitle: CM1B Huge Architecture Dump\ntype: note\ndate: 2026-12-20\ntags:\n  - note\nai-first: true\n---\n\n"
            "## Details\nCross-Memory One Brain notes.\n" + ("Long line for size test.\n" * 1500),
        )
        vault_ops.invalidate_entity_index()
        inv = wiki_gardener.scan_inventory(self.vault, force_rescan=True, state_root=self.state)
        packet_sources = {s["path"] for pkt in inv["packets"] for s in pkt["sources"]}
        self.assertIn(huge_inbox, packet_sources)

        # H5 & H6: Mid-undo failure marks batch reconcile_required, blocks new apply, and retry resumes cleanly!
        pinlist_inbox = "Inbox/automatic-notes/Pinlist Widget Kısayol Ayarı.md"
        cm1b_inbox = "Inbox/automatic-notes/CM1B Tanıtım Videosu Planı.md"
        orig_pinlist = (self.vault / pinlist_inbox).read_text(encoding="utf-8")
        orig_cm1b = (self.vault / cm1b_inbox).read_text(encoding="utf-8")

        plan = wiki_gardener.plan_garden(self.vault, selection=None, force_rescan=True, state_root=self.state)
        op_ids = [o["op_id"] for o in plan["operations"] if o["source_path"] in (pinlist_inbox, cm1b_inbox)]
        self.assertEqual(len(op_ids), 2, plan)
        applied = wiki_gardener.apply_garden_plan(self.vault, plan["plan_id"], op_ids=op_ids, state_root=self.state)
        self.assertEqual(applied["applied"], 2, applied)
        bid = applied["batch_id"]

        real_rollback = vault_ops._write_history.rollback
        calls = {"n": 0}

        def fail_second_undo(vault, uid, apply=False):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("transient disk error during undo step 2")
            return real_rollback(vault, uid, apply=apply)

        with patch.object(vault_ops._write_history, "rollback", side_effect=fail_second_undo):
            partial_undo = wiki_gardener.undo_garden_batch(self.vault, bid, apply=True, state_root=self.state)
        self.assertTrue(partial_undo.get("reconcile_required"), partial_undo)
        self.assertEqual(partial_undo["undone"], 1)

        # While reconcile_required, new plan applies MUST be refused!
        plan2 = wiki_gardener.plan_garden(self.vault, selection=None, force_rescan=True, state_root=self.state)
        if plan2["operations"]:
            blocked = wiki_gardener.apply_garden_plan(self.vault, plan2["plan_id"], state_root=self.state)
            self.assertTrue(blocked.get("preflight_failed") and blocked.get("reconcile_required"), blocked)

        # Resume undo -> skips already-undone step 1, finishes remaining step cleanly, restores exact bytes!
        plan_resume = wiki_gardener.undo_garden_batch(self.vault, bid, apply=False, state_root=self.state)
        self.assertEqual(plan_resume["eligible"], 1, plan_resume)
        self.assertEqual(plan_resume["already_undone"], 1, plan_resume)
        resumed = wiki_gardener.undo_garden_batch(self.vault, bid, apply=True, state_root=self.state)
        self.assertEqual(resumed["undone"], 1, resumed)
        self.assertFalse(resumed.get("error"), resumed)
        self.assertEqual((self.vault / pinlist_inbox).read_text(encoding="utf-8"), orig_pinlist)
        self.assertEqual((self.vault / cm1b_inbox).read_text(encoding="utf-8"), orig_cm1b)


class Stage3PlacementFeedbackAndConsolidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory(prefix="cm1b-stage3-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.vault = self.root / "vault"
        self.state = self.root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        _build_realistic_vault(self.vault)
        # Add realistic Pinlist decision fragmentation + WhatsApp board mention case!
        _write(
            self.vault / "Inbox/automatic-notes/Pinlist AI, Takvim ve Obsidian Entegrasyon Kararları.md",
            "---\ntitle: Pinlist AI, Takvim ve Obsidian Entegrasyon Kararları\ntype: decision\ndate: 2026-12-20\n"
            "tags:\n  - decision\nai-first: true\n---\n\n"
            "## For future agent\nPinlist uygulaması takvim ve Obsidian senkronizasyonunu yerel JSON üzerinden yürütür.\n",
        )
        _write(
            self.vault / "Inbox/automatic-notes/Pinlist Arayüz ve Tema Tercihleri.md",
            "---\ntitle: Pinlist Arayüz ve Tema Tercihleri\ntype: preference\ndate: 2026-12-21\n"
            "tags:\n  - preference\nai-first: true\n---\n\n"
            "## For future agent\nPinlist koyu tema ve sade kenarlıksız pencere görünümünü varsayılan tutar.\n",
        )
        _write(
            self.vault / "Inbox/automatic-notes/WhatsApp MCP entegrasyon fikri.md",
            "---\ntitle: WhatsApp MCP entegrasyon fikri\ntype: note\ndate: 2026-12-22\n"
            "tags:\n  - note\nai-first: true\n---\n\n"
            "## For future agent\nWhatsApp MCP entegrasyon fikri daha sonra değerlendirilmek üzere Pinlist görev panosuna not edildi.\n",
        )
        self._env = patch.dict(
            os.environ,
            {
                "OBSIDIAN_VAULT_PATH": str(self.vault),
                "OBSIDIAN_LIVE_CAPTURE": "1",
                "OBSIDIAN_SEARCH_SEMANTIC": "0",
            },
        )
        self._env.start()
        self.addCleanup(self._env.stop)
        vault_ops.invalidate_entity_index()

    def test_real_pinlist_vs_whatsapp_board_mention_and_packet_id_alignment(self) -> None:
        # M7: Verify 0 ref/path mismatches and 0 self-update recommendations across all packets!
        inv = wiki_gardener.scan_inventory(self.vault, force_rescan=True, state_root=self.state)
        for pkt in inv["packets"]:
            ref_to_path = {h["ref"]: h["path"] for h in pkt["canonical_homes"]}
            for s in pkt["sources"]:
                rec = s.get("recommendation") or {}
                self.assertNotEqual(rec.get("target_path"), s["path"])
                if rec.get("parent_ref"):
                    self.assertEqual(ref_to_path.get(rec["parent_ref"]), rec.get("parent_path"))

        # Shared placement solves BOTH Pinlist decisions while refusing to auto-parent WhatsApp board mention!
        plan = wiki_gardener.plan_garden(self.vault, selection=None, force_rescan=True, dry_run=True, state_root=self.state)
        by_src = {o["source_path"]: o for o in plan["operations"] if o["action"] == "set_parent"}
        p1 = "Inbox/automatic-notes/Pinlist AI, Takvim ve Obsidian Entegrasyon Kararları.md"
        p2 = "Inbox/automatic-notes/Pinlist Arayüz ve Tema Tercihleri.md"
        wa = "Inbox/automatic-notes/WhatsApp MCP entegrasyon fikri.md"
        self.assertIn(p1, by_src, plan["operations"])
        self.assertEqual(by_src[p1]["target_path"], "wiki/projects/Pinlist Projesi.md")
        self.assertIn(p2, by_src, plan["operations"])
        self.assertEqual(by_src[p2]["target_path"], "wiki/projects/Pinlist Projesi.md")
        self.assertNotIn(wa, by_src)

        # Multi-word sub-project precision guard: "Hermes STT" MUST NOT auto-parent onto
        # "Hermes Antigravity OAuth Kurulum Asistanı" purely on the shared first word "Hermes"!
        _write(
            self.vault / "wiki/projects/Hermes Antigravity OAuth Kurulum Asistanı.md",
            "---\ntitle: Hermes Antigravity OAuth Kurulum Asistanı\ntype: project\ndate: 2026-12-09\n"
            "tags:\n  - project\nai-first: true\n---\n\n## For future agent\nOAuth kurulum asistanı.\n",
        )
        _write(
            self.vault / "Inbox/automatic-notes/Hermes STT Mikrofon Ayarları.md",
            "---\ntitle: Hermes STT Mikrofon Ayarları\ntype: note\ndate: 2026-12-23\n"
            "tags:\n  - note\nai-first: true\n---\n\n## For future agent\nHermes STT Gemini Transcribe 1 kullanır.\n",
        )
        vault_ops.invalidate_entity_index()
        plan_sub = wiki_gardener.plan_garden(self.vault, selection=None, force_rescan=True, dry_run=True, state_root=self.state)
        sub_parents = {o["source_path"]: o["target_path"] for o in plan_sub["operations"] if o["action"] == "set_parent"}
        self.assertNotIn("Inbox/automatic-notes/Hermes STT Mikrofon Ayarları.md", sub_parents)

    def test_structured_feedback_standalone_and_ambiguous_semantic_mode(self) -> None:
        plan = wiki_gardener.plan_garden(self.vault, selection=None, force_rescan=True, state_root=self.state)
        p1 = "Inbox/automatic-notes/Pinlist AI, Takvim ve Obsidian Entegrasyon Kararları.md"
        op = next(o for o in plan["operations"] if o["source_path"] == p1)
        # Dismiss with structured reason `standalone` -> suppresses ALL future set_parent for that note version!
        dis = wiki_gardener.dismiss_garden_operation(
            self.vault, plan["plan_id"], op["op_id"], reason="standalone", state_root=self.state,
        )
        self.assertTrue(dis["dismissed"])
        self.assertEqual(dis["reason"], "standalone")
        plan_again = wiki_gardener.plan_garden(self.vault, selection=None, force_rescan=True, dry_run=True, state_root=self.state)
        self.assertNotIn(p1, {o["source_path"] for o in plan_again["operations"] if o["action"] == "set_parent"})

        # Ambiguous AI mode: calls LLM ONLY for unresolved sources (e.g. WhatsApp) and emits disclosure!
        sel = ProviderSelection(provider="ollama", model="qwen2.5:7b")
        seen_sources: list[str] = []

        def fake_reply(_sel, messages, _sid):
            payload = json.loads(messages[1]["content"])
            for s in payload["sources"]:
                seen_sources.append(s["title"])
            return json.dumps({"operations": []})

        with patch.object(wiki_gardener, "text_reply", side_effect=fake_reply):
            amb = wiki_gardener.plan_garden(
                self.vault, selection=sel, mode="ambiguous", force_rescan=True, dry_run=True, state_root=self.state,
            )
        self.assertTrue(amb["model_disclosure"]["is_local"])
        self.assertEqual(amb["model_disclosure"]["mode"], "ambiguous")
        self.assertGreaterEqual(amb["model_disclosure"]["packets_sent"], 1)
        # Already deterministically resolved Pinlist Arayüz preference should NOT be re-sent to LLM in ambiguous mode!
        self.assertNotIn("Pinlist Arayüz ve Tema Tercihleri", seen_sources)

    def test_promote_note_and_consolidate_note_apply_and_byte_exact_undo(self) -> None:
        # 1. Promote an already-owned Inbox decision into wiki/decisions/ + undo restores original location!
        owned_dec = "Inbox/automatic-notes/Pinlist Yerel Depolama Kararı.md"
        _write(
            self.vault / owned_dec,
            "---\ntitle: Pinlist Yerel Depolama Kararı\ntype: decision\ndate: 2026-12-22\nstatus: active\n"
            "project: \"[[Pinlist Projesi]]\"\ntags:\n  - decision\nai-first: true\n---\n\n"
            "## For future agent\nPinlist yerel JSON deposunu kilitli olarak yazar.\n",
        )
        # 2. Consolidate a duplicate Inbox automatic note into an existing canonical note + undo restores BOTH!
        dup_inbox = "Inbox/automatic-notes/Pinlist Bildirim Mimarisi.md"
        _write(
            self.vault / dup_inbox,
            "---\ntitle: Pinlist Bildirim Mimarisi\ntype: decision\ndate: 2026-12-23\nstatus: active\n"
            "tags:\n  - decision\nai-first: true\n---\n\n"
            "## Details\n- Pinlist bildirim penceresi maksimum 350 ms gecikmeyle açılır.\n",
        )
        orig_owned = (self.vault / owned_dec).read_text(encoding="utf-8")
        orig_dup = (self.vault / dup_inbox).read_text(encoding="utf-8")
        canon_dec = "wiki/decisions/Pinlist Bildirim Mimarisi.md"
        orig_canon = (self.vault / canon_dec).read_text(encoding="utf-8")
        vault_ops.invalidate_entity_index()

        plan = wiki_gardener.plan_garden(
            self.vault, selection=None, include_existing_linked=True, include_promotions=True,
            force_rescan=True, state_root=self.state,
        )
        promote_ops = [o for o in plan["operations"] if o["action"] == "promote_note" and o["source_path"] == owned_dec]
        consol_ops = [o for o in plan["operations"] if o["action"] == "consolidate_note" and o["source_path"] == dup_inbox]
        self.assertEqual(len(promote_ops), 1, plan["operations"])
        self.assertEqual(promote_ops[0]["target_path"], "wiki/decisions/Pinlist Yerel Depolama Kararı.md")
        self.assertEqual(len(consol_ops), 1, plan["operations"])
        self.assertEqual(consol_ops[0]["target_path"], canon_dec)

        applied = wiki_gardener.apply_garden_plan(
            self.vault, plan["plan_id"],
            op_ids=[promote_ops[0]["op_id"], consol_ops[0]["op_id"]],
            state_root=self.state,
        )
        self.assertGreaterEqual(applied["applied"], 2, applied)
        self.assertTrue((self.vault / "wiki/decisions/Pinlist Yerel Depolama Kararı.md").is_file())
        self.assertFalse((self.vault / owned_dec).exists())
        self.assertIn("maksimum 350 ms", (self.vault / canon_dec).read_text(encoding="utf-8"))
        # Zero deletion: duplicate source stays on disk marked status: merged!
        self.assertTrue((self.vault / dup_inbox).is_file())
        self.assertIn("status: merged", (self.vault / dup_inbox).read_text(encoding="utf-8"))

        # Grouped undo restores EVERY moved & consolidated file byte-for-byte!
        undone = wiki_gardener.undo_garden_batch(self.vault, applied["batch_id"], apply=True, state_root=self.state)
        self.assertFalse(undone.get("error"), undone)
        self.assertTrue((self.vault / owned_dec).is_file())
        self.assertFalse((self.vault / "wiki/decisions/Pinlist Yerel Depolama Kararı.md").exists())
        self.assertEqual((self.vault / owned_dec).read_text(encoding="utf-8"), orig_owned)
        self.assertEqual((self.vault / dup_inbox).read_text(encoding="utf-8"), orig_dup)
        self.assertEqual((self.vault / canon_dec).read_text(encoding="utf-8"), orig_canon)

    def test_write_history_rollback_works_without_mcp_dir_on_sys_path(self) -> None:
        # Regression: write_history._check_undo_path must resolve vault_ops via _vault_ops_module()
        # so Desktop/CLI grouped undo works when `payload/mcp` is NOT on sys.path!
        note_rel = "Inbox/automatic-notes/Pinlist Widget Kısayol Ayarı.md"
        orig = (self.vault / note_rel).read_text(encoding="utf-8")
        upd = vault_ops.update_note(note_rel, project="wiki/projects/Pinlist Projesi.md")
        self.assertTrue(upd.get("written") and upd.get("undo_operation"), upd)
        uid = upd["undo_operation"]
        saved_top = sys.modules.pop("vault_ops", None)
        mcp_dir = str(Path(vault_ops.__file__).resolve().parent)
        clean_path = [p for p in sys.path if os.path.normcase(os.path.abspath(p or ".")) != os.path.normcase(mcp_dir)]
        try:
            with patch.object(sys, "path", clean_path):
                rb = vault_ops._write_history.rollback(self.vault, uid, apply=True)
            self.assertTrue(rb.get("applied"), rb)
            self.assertEqual((self.vault / note_rel).read_text(encoding="utf-8"), orig)
        finally:
            if saved_top is not None:
                sys.modules["vault_ops"] = saved_top


class Phase5AIntegrityTests(unittest.TestCase):
    """Regression suite for all 10 HIGH bugs (H1-H10) and core Medium fixes (M1-M30)."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.vault = self.root / "vault"
        self.state = self.root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self._orig_env = {k: os.environ.get(k) for k in ("OBSIDIAN_VAULT_PATH", "CM1B_STATE_ROOT")}
        os.environ["OBSIDIAN_VAULT_PATH"] = str(self.vault)
        os.environ["CM1B_STATE_ROOT"] = str(self.state)
        self._vault_ctx = vault_ops.bind_vault(self.vault)
        self._vault_ctx.__enter__()
        vault_ops.invalidate_entity_index()

        _write(self.vault / "wiki/projects/Atlas App.md", "---\ntitle: Atlas App\ntype: project\nstatus: active\n---\n\nAtlas main project.\n")
        _write(self.vault / "wiki/projects/Boreal Engine.md", "---\ntitle: Boreal Engine\ntype: project\nstatus: active\n---\n\nBoreal core engine.\n")
        _write(
            self.vault / "wiki/decisions/Release schedule.md",
            "---\ntitle: Release schedule\ntype: decision\nstatus: active\nproject: \"[[Atlas App]]\"\n---\n\nAtlas ships monthly.\n",
        )
        _write(
            self.vault / "wiki/notes/Sprint Notes.md",
            "---\ntitle: Sprint Notes\ntype: note\nstatus: active\nproject: \"[[Atlas App]]\"\n---\n\nAtlas sprint notes.\n",
        )
        vault_ops.invalidate_entity_index()

    def tearDown(self) -> None:
        self._vault_ctx.__exit__(None, None, None)
        vault_ops.invalidate_entity_index()
        for k, v in self._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_h1_cross_project_exact_title_isolation(self) -> None:
        # 1. Canonical entity owned by Atlas: prepare_write for Boreal MUST NOT silently route to Atlas!
        prep = knowledge_router.prepare_write(
            self.vault,
            "Boreal Engine release schedule is quarterly.",
            title="Release schedule",
            note_type="decision",
            project_hint="wiki/projects/Boreal Engine.md",
            state_root=self.state,
        )
        self.assertEqual(prep["recommendation"]["action"], "review", prep["recommendation"])
        self.assertEqual(prep["recommendation"]["reason"], "cross_project_exact_title_conflict")

        # 2. Archive maintenance resolver MUST stage BOTH canonical (step 2) and non-canonical (step 3) cross-project collisions!
        eidx = vault_ops.build_entity_index(self.vault)
        for title_case, ntype in (("Release schedule", "decision"), ("Sprint Notes", "note")):
            plan = am._resolve_proposal_plan(
                self.vault,
                {
                    "action": "create",
                    "target": "",
                    "project": "C2",
                    "title": title_case,
                    "type": ntype,
                    "facts": ["Boreal Engine ships quarterly"],
                    "relations": [],
                    "related": [],
                    "aliases": [],
                },
                {"C1": "wiki/projects/Atlas App.md", "C2": "wiki/projects/Boreal Engine.md"},
                eidx=eidx,
            )
            self.assertEqual(plan["decision"], "stage", (title_case, plan))
            self.assertEqual(plan["reason"], "cross_project_target_conflict", (title_case, plan))

    def test_h2_archive_grounding_negation_values_and_unconfirmed_assistant(self) -> None:
        # 1. Standalone "is not" negation contradiction
        recs_neg = [{"role": "user", "content": "Atlas sync is not enabled on Linux right now."}]
        ok_neg, reasons_neg = am.validate_proposals(
            [{"title": "Atlas sync", "type": "note", "facts": ["Atlas sync is enabled on Linux"]}],
            recs_neg,
        )
        self.assertEqual(ok_neg, [])
        self.assertIn("polarity_contradiction", reasons_neg)

        # 2. Day-of-week & numeric value mismatch
        recs_day = [{"role": "user", "content": "Atlas cuma yayimlanacak ve 8080 portunda calisacak."}]
        ok_day, reasons_day = am.validate_proposals(
            [{"title": "Atlas release", "type": "note", "facts": [
                "Atlas pazartesi yayimlanacak",
                "Atlas 9000 portunda calisacak",
            ]}],
            recs_day,
        )
        self.assertEqual(ok_day, [])
        self.assertEqual(reasons_day.count("value_contradiction"), 2, reasons_day)

        # 3. Assistant-only unconfirmed proposal rejected (even when user's QUESTION shares 2 words!), confirmed accepted
        recs_unconf = [
            {"role": "user", "content": "What backend should Boreal consider?"},
            {"role": "assistant", "content": "You could try CockroachDB backend for Boreal."},
        ]
        ok_u, reasons_u = am.validate_proposals(
            [{"title": "Boreal DB", "type": "decision", "facts": ["Boreal uses CockroachDB backend"]}],
            recs_unconf,
        )
        self.assertEqual(ok_u, [])
        self.assertIn("assistant_unconfirmed", reasons_u)

        recs_conf = recs_unconf + [{"role": "user", "content": "Tamam onayliyorum, oyle yapalim."}]
        ok_c, _ = am.validate_proposals(
            [{"title": "Boreal DB", "type": "decision", "facts": ["Boreal uses CockroachDB backend"]}],
            recs_conf,
        )
        self.assertEqual(len(ok_c), 1)

    def test_h3_supersedes_blocked_on_project_and_update_enrichments(self) -> None:
        ok, reason = knowledge_schema.validate_relation("decision", "project", "supersedes")
        self.assertFalse(ok)
        self.assertIn("incompatible_supersedes_role", reason)

        eidx = vault_ops.build_entity_index(self.vault)
        plan = am._resolve_proposal_plan(
            self.vault,
            {
                "action": "update",
                "target": "C1",
                "project": "",
                "title": "Atlas App",
                "type": "project",
                "facts": ["Atlas App added metrics"],
                "relations": [{"verb": "supersedes", "target": "C2"}],
                "related": ["C2"],
                "aliases": [],
            },
            {"C1": "wiki/projects/Atlas App.md", "C2": "wiki/projects/Boreal Engine.md"},
            eidx=eidx,
        )
        self.assertEqual(plan["decision"], "update")
        self.assertFalse(any(r["verb"] == "supersedes" for r in plan.get("typed_relations") or ()))

    def test_h4_pending_review_preview_renders_routing_and_drops_on_redirect(self) -> None:
        from cm1b_install import review as rev_mod

        item = {
            "title": "Atlas Caching",
            "body": "- Use Redis for session cache.",
            "source": {
                "kind": "archive",
                "routing": {
                    "note_type": "decision",
                    "action": "create",
                    "project": "wiki/projects/Atlas App.md",
                    "relations": [{"verb": "uses", "target": "wiki/projects/Boreal Engine.md"}],
                    "candidate_revs": {"wiki/projects/Atlas App.md": "rev-1"},
                },
            },
        }
        key = "a" * 32
        default_path = f"Inbox/review/{key[:8]} - Atlas Caching.md"
        # Matching destination keeps routing AND renders it in resulting_note()!
        eff_same = rev_mod._effective_routing(key, item, "new", default_path)
        self.assertEqual(eff_same["project"], "wiki/projects/Atlas App.md")
        md, _ = rev_mod.resulting_note(
            rev_mod.Preview(key, item["title"], item["body"], "new", default_path, None, "tok", routing=eff_same),
            today="2026-12-27",
        )
        self.assertIn("type: decision", md)
        self.assertIn("[[Atlas App]]", md)
        self.assertIn("- uses [[Boreal Engine]]", md)

        # Redirecting destination to a different existing note drops stale project/relations!
        eff_redir = rev_mod._effective_routing(key, item, "existing", "wiki/projects/Boreal Engine.md")
        self.assertNotIn("project", eff_redir)
        self.assertNotIn("relations", eff_redir)

    def test_h5_quick_mode_never_calls_llm_even_with_selection(self) -> None:
        from cm1b_install.maintenance_providers import ProviderSelection

        _write(
            self.vault / "Inbox/automatic-notes/Atlas Logging.md",
            "---\ntitle: Atlas Logging\ntype: decision\nstatus: active\n---\n\nAtlas App uses structured JSON logs.\n",
        )
        vault_ops.invalidate_entity_index()
        sel = ProviderSelection(provider="ollama", model="qwen3:8b")
        with patch.object(wiki_gardener, "text_reply", side_effect=AssertionError("LLM must not be called in quick mode")):
            plan = wiki_gardener.plan_garden(
                self.vault, selection=sel, mode="quick", force_rescan=True, state_root=self.state,
            )
        self.assertEqual(plan["mode"], "deterministic")
        self.assertEqual(plan["model_disclosure"]["packets_sent"], 0)

    def test_h6_h7_missing_manifest_reconcile_dryrun_immutable_and_3state_crash_recovery(self) -> None:
        note_rel = "Inbox/automatic-notes/Atlas Cache Policy.md"
        _write(
            self.vault / note_rel,
            "---\ntitle: Atlas Cache Policy\ntype: decision\nstatus: active\n---\n\nAtlas App caches config for 60s.\n",
        )
        orig_bytes = (self.vault / note_rel).read_bytes()
        vault_ops.invalidate_entity_index()

        plan = wiki_gardener.plan_garden(self.vault, mode="quick", force_rescan=True, state_root=self.state)
        self.assertEqual(len(plan["operations"]), 1, plan)
        applied = wiki_gardener.apply_garden_plan(self.vault, plan["plan_id"], state_root=self.state)
        self.assertEqual(applied["applied"], 1, applied)
        batch_id = applied["batch_id"]
        uid = applied["operations"][0]["undo_operation"]

        # H7: Simulate crash right AFTER physical rollback succeeded but BEFORE garden-batches.json updated!
        rb_phys = vault_ops._write_history.rollback(self.vault, uid, apply=True)
        self.assertTrue(rb_phys.get("applied"), rb_phys)
        self.assertEqual((self.vault / note_rel).read_bytes(), orig_bytes)

        # Dry-run MUST report eligible without mutating garden-batches.json!
        bpath = wiki_gardener._gardener_dir(self.vault, self.state) / "garden-batches.json"
        bjson_before = bpath.read_bytes()
        dry_u = wiki_gardener.undo_garden_batch(self.vault, batch_id, apply=False, state_root=self.state)
        self.assertFalse(dry_u.get("error"), dry_u)
        self.assertEqual(bpath.read_bytes(), bjson_before)

        # Apply reconciles the already-before step cleanly AND resets plan op back to pending (M3)!
        real_u = wiki_gardener.undo_garden_batch(self.vault, batch_id, apply=True, state_root=self.state)
        self.assertFalse(real_u.get("error"), real_u)
        self.assertTrue(any(s.get("reconciled_already_before") for s in real_u["steps"]), real_u)
        reloaded_plans = wiki_gardener.list_garden_plans(self.vault, state_root=self.state)
        self.assertEqual(reloaded_plans[0]["status"], "pending")

        # H6: Missing manifest on a committed step MUST return reconcile_required (NEVER silently mark undone)!
        applied2 = wiki_gardener.apply_garden_plan(self.vault, plan["plan_id"], state_root=self.state)
        self.assertEqual(applied2["applied"], 1, applied2)
        uid2 = applied2["operations"][0]["undo_operation"]
        (vault_ops._write_history.history_base(self.vault) / uid2 / "manifest.json").unlink()
        bjson_before2 = bpath.read_bytes()
        dry_miss = wiki_gardener.undo_garden_batch(self.vault, applied2["batch_id"], apply=False, state_root=self.state)
        self.assertTrue(dry_miss.get("reconcile_required"), dry_miss)
        self.assertEqual(bpath.read_bytes(), bjson_before2)

    def test_h8_h9_h10_block_preserving_consolidation_target_rev_pin_and_multi_supersedes(self) -> None:
        # H9: Consolidate a note containing prose, numbered list, code block, and 18 distinct items (no 15-item cap!)
        canon_rel = "wiki/decisions/Atlas Sync Protocol.md"
        dup_rel = "Inbox/automatic-notes/Atlas Sync Protocol.md"
        _write(
            self.vault / canon_rel,
            "---\ntitle: Atlas Sync Protocol\ntype: decision\nstatus: active\nproject: \"[[Atlas App]]\"\n---\n\nInitial sync spec.\n",
        )
        many_bullets = "\n".join(f"- Unique bullet fact number {i} for Atlas Sync." for i in range(1, 19))
        _write(
            self.vault / dup_rel,
            "---\ntitle: Atlas Sync Protocol\ntype: decision\nstatus: active\n---\n\n"
            "Prose paragraph explaining exponential backoff jitter.\n\n"
            "1. First numbered recovery step.\n\n"
            "```python\nbackoff = min(60, 2 ** attempt)\n```\n\n"
            f"{many_bullets}\n",
        )
        vault_ops.invalidate_entity_index()
        plan = wiki_gardener.plan_garden(
            self.vault, mode="quick", include_existing_linked=True, include_promotions=True,
            force_rescan=True, state_root=self.state,
        )
        cops = [o for o in plan["operations"] if o["action"] == "consolidate_note" and o["source_path"] == dup_rel]
        self.assertEqual(len(cops), 1, plan["operations"])
        # Real two-file unified diff in preview!
        self.assertIn("exponential backoff jitter", cops[0]["diff_preview"])
        self.assertIn("status: merged", cops[0]["diff_preview"])

        # H8: If target mutates before apply, preflight refuses stale target rev!
        orig_canon = (self.vault / canon_rel).read_text(encoding="utf-8")
        (self.vault / canon_rel).write_text(orig_canon + "\nExternal edit.\n", encoding="utf-8")
        stale_res = wiki_gardener.apply_garden_plan(self.vault, plan["plan_id"], op_ids=[cops[0]["op_id"]], state_root=self.state)
        self.assertTrue(stale_res.get("preflight_failed") and stale_res.get("stale"), stale_res)

        # Restore target & apply consolidation cleanly: ALL prose, code, numbered item & bullet 18 MUST appear!
        (self.vault / canon_rel).write_text(orig_canon, encoding="utf-8")
        vault_ops.invalidate_entity_index()
        ok_res = wiki_gardener.apply_garden_plan(self.vault, plan["plan_id"], op_ids=[cops[0]["op_id"]], state_root=self.state)
        self.assertGreaterEqual(ok_res["applied"], 1, ok_res)
        merged_canon = (self.vault / canon_rel).read_text(encoding="utf-8")
        self.assertIn("exponential backoff jitter", merged_canon)
        self.assertIn("1. First numbered recovery step.", merged_canon)
        self.assertIn("backoff = min(60, 2 ** attempt)", merged_canon)
        self.assertIn("Unique bullet fact number 18", merged_canon)

        # H10: Preserving multi-supersedes history in vault_ops.update_note!
        old_a = "wiki/decisions/Old Auth A.md"
        old_b = "wiki/decisions/Old Auth B.md"
        new_c = "wiki/decisions/Unified Auth C.md"
        _write(self.vault / old_a, "---\ntitle: Old Auth A\ntype: decision\nstatus: active\n---\n\nOld A.\n")
        _write(self.vault / old_b, "---\ntitle: Old Auth B\ntype: decision\nstatus: active\n---\n\nOld B.\n")
        _write(self.vault / new_c, "---\ntitle: Unified Auth C\ntype: decision\nstatus: active\n---\n\nNew C.\n")
        vault_ops.invalidate_entity_index()
        u1 = vault_ops.update_note(new_c, relations=[{"verb": "supersedes", "target": old_a}])
        self.assertTrue(u1["written"], u1)
        u2 = vault_ops.update_note(new_c, relations=[{"verb": "supersedes", "target": old_b}])
        self.assertTrue(u2["written"], u2)
        final_c = (self.vault / new_c).read_text(encoding="utf-8")
        self.assertIn("Old Auth A", final_c)
        self.assertIn("Old Auth B", final_c)

    def test_m24_m27_m29_m30_project_bindings_guards_and_budget(self) -> None:
        # M29: Incidental prose body mention of Atlas MUST NOT put an unowned decision into Atlas active_decisions!
        _write(
            self.vault / "wiki/decisions/Unrelated Mention.md",
            "---\ntitle: Unrelated Mention\ntype: decision\nstatus: active\n---\n\nUnlike [[Atlas App]], we chose Go.\n",
        )
        # M30: Superseded live-capture decision MUST NOT leak into recent_captured_decisions!
        _write(
            self.vault / "Inbox/live-captures/Old Captured Decision.md",
            "---\ntitle: Old Captured Decision\ntype: decision\norigin: live-capture\nstatus: captured\nproject: \"[[Atlas App]]\"\n---\n\nOld choice.\n",
        )
        _write(
            self.vault / "wiki/decisions/New Active Decision.md",
            "---\ntitle: New Active Decision\ntype: decision\nstatus: active\nproject: \"[[Atlas App]]\"\nsupersedes: \"[[Old Captured Decision]]\"\n---\n\nNew choice.\n",
        )
        vault_ops.invalidate_entity_index()
        ctx = project_bindings.build_project_context(
            self.vault, project="wiki/projects/Atlas App.md", max_chars=450, compact=True, state_root=self.state,
        )
        self.assertEqual({d["title"] for d in ctx["active_decisions"]}, {"New Active Decision", "Release schedule"})
        self.assertNotIn("Unrelated Mention", {d["title"] for d in ctx["active_decisions"]})
        self.assertEqual(ctx["recent_captured_decisions"], [])
        # M27: Strict JSON envelope budget respected!
        self.assertLessEqual(len(json.dumps(ctx, ensure_ascii=False)), 1600)

    def test_phase5b_decoupled_promotions_conflict_repair_auto_mode_and_map_diff(self) -> None:
        # 1. Owned Inbox decision surfaces for promotion EVEN with include_existing_linked=False!
        owned_inbox = "Inbox/automatic-notes/Atlas Retry Rule.md"
        _write(
            self.vault / owned_inbox,
            "---\ntitle: Atlas Retry Rule\ntype: decision\nstatus: active\nproject: \"[[Atlas App]]\"\n---\n\nRetry 3 times.\n",
        )
        # 2. Existing decision -> decision invalid parent conflict gets repaired via `repair_conflict` and undone byte-for-byte!
        parent_dec = "wiki/decisions/Base Approval Rule.md"
        bad_child = "wiki/decisions/Sub Approval Rule.md"
        _write(self.vault / parent_dec, "---\ntitle: Base Approval Rule\ntype: decision\nstatus: active\nproject: \"[[Atlas App]]\"\n---\n\nBase rule.\n")
        _write(self.vault / bad_child, "---\ntitle: Sub Approval Rule\ntype: decision\nstatus: active\nproject: \"[[Base Approval Rule]]\"\n---\n\nSub rule.\n")
        orig_bad = (self.vault / bad_child).read_bytes()
        vault_ops.invalidate_entity_index()

        plan = wiki_gardener.plan_garden(
            self.vault, mode="quick", include_existing_linked=False, include_promotions=True,
            include_conflict_repairs=True, force_rescan=True, state_root=self.state,
        )
        promo_ops = [o for o in plan["operations"] if o["action"] == "promote_note" and o["source_path"] == owned_inbox]
        repair_ops = [o for o in plan["operations"] if o["action"] == "repair_conflict" and o["source_path"] == bad_child]
        self.assertEqual(len(promo_ops), 1, plan["operations"])
        self.assertEqual(len(repair_ops), 1, plan["operations"])
        self.assertIn("-project:", repair_ops[0]["diff_preview"])
        self.assertIn("relates_to", repair_ops[0]["diff_preview"])

        # Apply conflict repair -> ownership_conflicts drops to 0; undo restores exact bytes!
        applied = wiki_gardener.apply_garden_plan(
            self.vault, plan["plan_id"], op_ids=[repair_ops[0]["op_id"]], state_root=self.state,
        )
        self.assertEqual(applied["applied"], 1, applied)
        vault_ops.invalidate_entity_index()
        self.assertEqual(vault_ops.vault_health()["curation"]["ownership_conflicts"]["count"], 0)
        repaired_txt = (self.vault / bad_child).read_text(encoding="utf-8")
        self.assertIn("- relates_to [[Base Approval Rule]]", repaired_txt)
        undone = wiki_gardener.undo_garden_batch(self.vault, applied["batch_id"], apply=True, state_root=self.state)
        self.assertFalse(undone.get("error"), undone)
        self.assertEqual((self.vault / bad_child).read_bytes(), orig_bad)

        # 3. `mode="auto"` defaults to quick before consent; uses remembered mode after explicit consent!
        sel = ProviderSelection(provider="ollama", model="qwen3:8b")
        with patch.object(wiki_gardener, "text_reply", side_effect=AssertionError("auto without consent must stay quick")):
            auto_pre = wiki_gardener.plan_garden(self.vault, selection=sel, mode="auto", dry_run=True, state_root=self.state)
        self.assertEqual(auto_pre["mode"], "deterministic")
        wiki_gardener.save_gardener_preferences(
            self.vault, mode="ambiguous", ai_consented=True, provider="ollama", model="qwen3:8b", state_root=self.state,
        )
        prefs = wiki_gardener.read_gardener_preferences(self.vault, state_root=self.state)
        self.assertEqual(prefs["mode"], "ambiguous")
        self.assertTrue(prefs["ai_consented"])

        # 4. CLI non-zero exit code on missing plan / error (L2) and real map diff preview (M34)!
        rc_err = wiki_gardener.main(["--vault", str(self.vault), "--state-root", str(self.state), "--apply", "nonexistent-plan"])
        self.assertEqual(rc_err, 1)
        map_prev = project_bindings.refresh_project_map(self.vault, "wiki/projects/Atlas App.md", dry_run=True)
        self.assertTrue(map_prev.get("would_update"), map_prev)
        self.assertIn("cm1b:map:start", map_prev.get("diff_preview", ""))

    def test_phase5c_global_multilingual_unicode_para_and_negative_title_guard(self) -> None:
        # 1. CJK & Cyrillic entity keys NEVER collide to shared ASCII tokens ("東京 API" != "北京 API")!
        self.assertNotEqual(vault_ops._entity_key("東京 API 設計"), vault_ops._entity_key("北京 API 設計"))
        self.assertIn("東京", vault_ops._entity_key("東京 API 設計"))
        self.assertIn("проект", vault_ops._entity_key("Проект Аврора"))

        # 2. PARA & Johnny.Decimal & multilingual folder roles + auto-discovered Vault Profile
        self.assertEqual(knowledge_schema.classify_document_role("01 Projekte/Solar.md"), "project")
        self.assertEqual(knowledge_schema.classify_document_role("10.02 Entscheidungen/Auth.md"), "decision")
        self.assertEqual(knowledge_schema.classify_document_role("Tableros/Kanban.md"), "task-board")
        self.assertTrue(knowledge_schema.is_inbox_path("00-Inbox/draft.md"))
        self.assertTrue(knowledge_schema.is_inbox_path("Posteingang/note.md"))

        de_vault = self.root / "de-para-vault"
        _write(de_vault / "01 Projekte/Nordstern.md", "---\ntitle: Nordstern\ntype: project\nstatus: active\n---\n\n## Änderungen\n\nInitial.\n")
        _write(de_vault / "02 Entscheidungen/Datenbank.md", "---\ntitle: Datenbank\ntype: decision\nstatus: active\nproject: \"[[Nordstern]]\"\n---\n\nPostgres.\n")
        _write(
            de_vault / "Inbox/automatic-notes/Nordstern Cache.md",
            "---\ntitle: Nordstern Cache\ntype: decision\nstatus: active\nproject: \"[[Nordstern]]\"\n---\n\nRedis.\n",
        )
        prof = knowledge_schema.discover_vault_profile(de_vault)
        self.assertEqual(prof["role_folders"].get("decision"), "02 Entscheidungen")
        self.assertEqual(prof["preferred_update_heading"], "Änderungen")

        # Gardener promotion respects German PARA vault's real `02 Entscheidungen/` folder!
        de_plan = wiki_gardener.plan_garden(
            de_vault, mode="quick", include_promotions=True, force_rescan=True, state_root=self.state,
        )
        de_promos = [o for o in de_plan["operations"] if o["action"] == "promote_note"]
        self.assertEqual(len(de_promos), 1, de_plan["operations"])
        self.assertEqual(de_promos[0]["target_path"], "02 Entscheidungen/Nordstern Cache.md")

        # 3. Multilingual opt-out detection (DE/FR/ES/RU/JA)
        for phrase in (
            "Bitte nicht speichern.",
            "Ne pas enregistrer cette discussion.",
            "Por favor no guardes esto.",
            "Не сохраняй это в заметки.",
            "これは保存しないでください。",
        ):
            self.assertTrue(am.explicit_opt_out([{"role": "user", "content": phrase}]), phrase)

        # 4. Negative / comparative title guard: NEVER auto-parent "Atlas App is not involved..." or "Alternatives to Atlas App"!
        for bad_title in (
            "Atlas App is not involved in billing",
            "Alternatives to Atlas App",
            "Atlas App yerine Postgres",
        ):
            prep = knowledge_router.prepare_write(
                self.vault, f"{bad_title} discussion.", title=bad_title, note_type="decision", state_root=self.state,
            )
            self.assertIsNone(prep["recommendation"].get("parent_path"), (bad_title, prep["recommendation"]))

    def test_phase5c_session_hooks_quality_feedback_and_crash_matrix(self) -> None:
        from cm1b_install import session_hooks

        # 1. Native optional SessionStart hook install / status / uninstall (preserving user hooks!)
        fake_home = self.root / "fake-home"
        claude_cfg = fake_home / ".claude/settings.json"
        _write(claude_cfg, json.dumps({"hooks": {"SessionStart": [{"matcher": "", "hooks": [{"type": "command", "command": "echo user-hook"}]}]}}))
        self.assertFalse(session_hooks.session_hook_status("claude-code", home=fake_home)["installed"])
        inst = session_hooks.install_session_hook("claude-code", self.vault, home=fake_home)
        self.assertTrue(inst["installed"])
        self.assertTrue(session_hooks.session_hook_status("claude-code", home=fake_home)["installed"])
        saved_cfg = json.loads(claude_cfg.read_text(encoding="utf-8"))
        self.assertEqual(len(saved_cfg["hooks"]["SessionStart"]), 2)
        uninst = session_hooks.uninstall_session_hook("claude-code", home=fake_home)
        self.assertTrue(uninst["removed"])
        after_cfg = json.loads(claude_cfg.read_text(encoding="utf-8"))
        self.assertEqual(len(after_cfg["hooks"]["SessionStart"]), 1)
        self.assertIn("user-hook", json.dumps(after_cfg))

        # 2. Vault-external note quality feedback loop surfaced in project_context & prepare_write!
        dec_path = "wiki/decisions/Release schedule.md"
        project_bindings.record_note_feedback(
            self.vault, dec_path, "outdated", note="Replaced by Q4 roadmap", state_root=self.state,
        )
        ctx = project_bindings.build_project_context(
            self.vault, project="wiki/projects/Atlas App.md", state_root=self.state,
        )
        self.assertEqual(len(ctx["flagged_notes"]), 1, ctx)
        self.assertEqual(ctx["flagged_notes"][0]["flag"], "outdated")
        self.assertIn("Quality warnings", ctx["context_brief"])
        prep = knowledge_router.prepare_write(
            self.vault, "Release schedule notes", title="Release schedule", state_root=self.state,
        )
        rel_card = next((c for c in prep["candidates"] if c["path"] == dec_path), None)
        self.assertIsNotNone(rel_card)
        self.assertTrue(rel_card.get("quality_feedback"), rel_card)
        clr = project_bindings.clear_note_feedback(self.vault, dec_path, state_root=self.state)
        self.assertEqual(clr["removed"], 1)

        # 3. Crash recovery matrix: genuinely unwritten preallocated step (committed=False + matching before_sha)
        note_rel = "Inbox/automatic-notes/Atlas Unwritten Check.md"
        _write(self.vault / note_rel, "---\ntitle: Atlas Unwritten Check\ntype: note\nstatus: active\n---\n\nUnwritten.\n")
        orig_bytes = (self.vault / note_rel).read_bytes()
        before_sha = vault_ops._write_history.digest(orig_bytes)
        gdir = wiki_gardener._gardener_dir(self.vault, self.state)
        bpath = gdir / "garden-batches.json"
        bstore = wiki_gardener._load_json(bpath, {"version": 1, "batches": []})
        bstore["batches"].insert(0, {
            "batch_id": "batch-unwritten-crash",
            "plan_id": "none",
            "status": "in_progress",
            "operations": [{
                "op_id": "op-unwritten",
                "source_path": note_rel,
                "target_path": "wiki/projects/Atlas App.md",
                "action": "set_parent",
                "undo_operation": "0" * 32,
                "source_before_sha": before_sha,
                "noop": False,
                "undo_status": "pending",
                "committed": False,
            }],
        })
        wiki_gardener._save_json(bpath, bstore)
        dry_unw = wiki_gardener.undo_garden_batch(self.vault, "batch-unwritten-crash", apply=False, state_root=self.state)
        self.assertFalse(dry_unw.get("reconcile_required"), dry_unw)
        real_unw = wiki_gardener.undo_garden_batch(self.vault, "batch-unwritten-crash", apply=True, state_root=self.state)
        self.assertEqual(real_unw["status"], "undone", real_unw)
        self.assertEqual((self.vault / note_rel).read_bytes(), orig_bytes)


class AstraFinalAuditRegressionTests(unittest.TestCase):
    """End-to-end regressions for every P0/P1 defect found in Astra 6.3 xhigh final audit."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.vault = self.root / "vault"
        self.state = self.root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self._orig_env = {k: os.environ.get(k) for k in ("OBSIDIAN_VAULT_PATH", "CM1B_STATE_ROOT")}
        os.environ["OBSIDIAN_VAULT_PATH"] = str(self.vault)
        os.environ["CM1B_STATE_ROOT"] = str(self.state)
        self._vault_ctx = vault_ops.bind_vault(self.vault)
        self._vault_ctx.__enter__()
        vault_ops.invalidate_entity_index()

    def tearDown(self) -> None:
        self._vault_ctx.__exit__(None, None, None)
        vault_ops.invalidate_entity_index()
        for k, v in self._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_p0_optout_p1_cross_subject_grounding_summary_unicode_and_jsonl_cursor(self) -> None:
        # P0: Natural multilingual opt-out phrases
        for phrase in (
            "Do not add this to memory",
            "Bitte speichere das nicht",
            "No lo guardes",
            "Ne mémorise pas ça",
        ):
            self.assertTrue(am.explicit_opt_out([{"role": "user", "content": phrase}]), phrase)

        # P1 H2: Cross-subject port/day swaps rejected!
        ok1, r1 = am.validate_proposals(
            [{"title": "Atlas Port", "type": "note", "facts": ["Atlas uses port 8080"]}],
            [{"role": "user", "content": "Atlas uses port 9000. Orion uses port 8080."}],
        )
        self.assertEqual(ok1, [], r1)
        self.assertIn("value_contradiction", r1)

        ok2, r2 = am.validate_proposals(
            [{"title": "Atlas Release", "type": "note", "facts": ["Atlas releases Friday"]}],
            [{"role": "user", "content": "Atlas releases Monday. Orion has a party Friday."}],
        )
        self.assertEqual(ok2, [], r2)
        self.assertIn("value_contradiction", r2)

        # Weak deferring confirmation & assistant-only & full-width question rejected!
        ok3, _ = am.validate_proposals(
            [{"title": "Atlas Cache", "type": "decision", "facts": ["Atlas uses Redis cache"]}],
            [{"role": "assistant", "content": "I recommend Redis cache for Atlas."},
             {"role": "user", "content": "OK, show the other options first."}],
        )
        self.assertEqual(ok3, [])

        ok4, _ = am.validate_proposals(
            [{"title": "Atlas Cache", "type": "decision", "facts": ["Atlas uses Redis cache"]}],
            [{"role": "assistant", "content": "Atlas uses Redis cache."}],
        )
        self.assertEqual(ok4, [])

        ok5, _ = am.validate_proposals(
            [{"title": "Atlas Deploy", "type": "note", "facts": ["Atlas deploys Redis"]}],
            [{"role": "user", "content": "Should Atlas deploy Redis？"}],
        )
        self.assertEqual(ok5, [])

        # Invented summary replaced by grounded fact!
        ok6, _ = am.validate_proposals(
            [{"title": "Atlas DB", "type": "note", "summary": "Atlas stores data on Pluto.",
              "facts": ["Atlas stores data in Postgres"]}],
            [{"role": "user", "content": "Atlas stores data in Postgres locally."}],
        )
        self.assertEqual(len(ok6), 1)
        self.assertNotIn("Pluto", ok6[0]["summary"])

        # Pure Japanese & Cyrillic grounding works natively!
        ok_ja, _ = am.validate_proposals(
            [{"title": "東京設定", "type": "note", "facts": ["東京プロジェクトはローカルで動作する"]}],
            [{"role": "user", "content": "東京プロジェクトはローカルで動作する仕様です。"}],
        )
        self.assertEqual(len(ok_ja), 1)
        ok_ru, _ = am.validate_proposals(
            [{"title": "Аврора Очередь", "type": "note", "facts": ["Проект Аврора использует очередь сообщений"]}],
            [{"role": "user", "content": "Проект Аврора использует очередь сообщений локально."}],
        )
        self.assertEqual(len(ok_ru), 1)

        # Partial trailing JSONL line does NOT advance cursor!
        jpath = self.root / "partial.jsonl"
        jpath.write_text('{"role":"user","content":"Valid first line."}\n{"role":"user","content":"Half-writ', encoding="utf-8")
        recs, max_ln = am._stream_jsonl_conversation("openclaw", jpath, after_line=0)
        self.assertEqual(len(recs), 1)
        self.assertEqual(max_ln, 1)

    def test_p1_retrieval_journal_decision_multilingual_board_and_mcp_review_type(self) -> None:
        # 1. Explicit `type: decision` inside `Journal/` MUST supersede `Decisions/Quasar Legacy.md` in search!
        _write(self.vault / "Decisions/Quasar Legacy.md",
               "---\ntitle: Quasar Legacy\ntype: decision\nstatus: active\n---\n\nQuasar Legacy uses polling.\n")
        _write(self.vault / "Journal/Quasar Modern.md",
               "---\ntitle: Quasar Modern\ntype: decision\nstatus: active\nsupersedes: \"[[Quasar Legacy]]\"\n---\n\nQuasar Modern replaces Quasar Legacy with webhooks.\n")
        vault_ops.invalidate_entity_index()
        hits = vault_ops.search("Quasar Legacy", limit=5, semantic=False)
        self.assertEqual(hits[0]["path"], "Journal/Quasar Modern.md", hits)

        # 2. Unmarked Markdown inside multilingual `Tableros/` is physically protected!
        _write(self.vault / "Tableros/Sprint.md", "# Sprint\n- [ ] Task\n")
        vault_ops.invalidate_entity_index()
        self.assertTrue(knowledge_schema.is_external_managed("Tableros/Sprint.md", "# Sprint\n"))
        self.assertIn("error", vault_ops.update_note("Tableros/Sprint.md", append="hijack"))

        # 3. Pending Notes routed new-note MCP payload validates cleanly against actual `obsidian_save_note` schema!
        tool = server.mcp._tool_manager.get_tool("obsidian_save_note")
        validated = tool.fn_metadata.arg_model.model_validate({
            "path": "Inbox/review/test.md", "title": "Test", "content": "Body", "summary": "Test",
            "type": "decision",
        })
        self.assertEqual(validated.type, "decision")

    def test_p1_lossless_consolidation_fence_repair_session_hook_exec_and_wire_budget(self) -> None:
        from cm1b_install import session_hooks

        # 1. Lossless consolidation keeps H1, short facts (`No`, `- X`), negation-distinct prose, and case-sensitive code!
        src = (
            "---\ntitle: Cache Policy\ntype: decision\n---\n\n"
            "# Specific terms\n\nNo\n\n- X\n\nEnable backups\n\n```python\nx = Foo\n```\n"
        )
        tgt = (
            "---\ntitle: Cache Policy\ntype: decision\n---\n\n"
            "Do not enable backups now.\n\n```python\nx = foo\n```\n"
        )
        new_blks, _, _, _ = wiki_gardener._compute_consolidation_plan(src, tgt, "[[Cache Policy]]", today="2026-12-27")
        joined = "\n".join(new_blks)
        for must_keep in ("# Specific terms", "No", "- X", "Enable backups", "x = Foo"):
            self.assertIn(must_keep, joined, new_blks)

        # 2. Fence-aware `repair_conflict` preserves `- part_of [[Base]]` inside fenced code!
        bad_doc = (
            "---\ntitle: Sub\ntype: decision\nproject: \"[[Base]]\"\n---\n\n"
            "Example:\n```markdown\n- part_of [[Base]]\n```\n"
        )
        after_rep, chg, err = wiki_gardener._compute_conflict_repair_transform(
            bad_doc, "wiki/decisions/Base.md", {"base": 1}, today="2026-12-27",
        )
        self.assertIsNone(err)
        self.assertTrue(chg)
        self.assertIn("```markdown\n- part_of [[Base]]\n```", after_rep)
        self.assertNotIn('project: "[[Base]]"', after_rep)

        # 3. Generated SessionStart hook executes `--workspace .` live from bound repo cwd + preserves sibling hooks!
        _write(self.vault / "wiki/projects/Kestrel.md", "---\ntitle: Kestrel\ntype: project\nstatus: active\n---\n\nKestrel app.\n")
        _write(self.vault / "wiki/projects/Loom.md", "---\ntitle: Loom\ntype: project\nstatus: active\n---\n\nLoom app.\n")
        _write(self.vault / "wiki/decisions/Loom Dep.md",
               "---\ntitle: Loom Dep\ntype: decision\nstatus: active\nproject: \"[[Loom]]\"\n---\n\n- depends_on [[Kestrel]]\n")
        vault_ops.invalidate_entity_index()
        repo_dir = self.root / "kestrel-repo"
        repo_dir.mkdir()
        project_bindings.add_binding(self.vault, repo_dir, "wiki/projects/Kestrel.md", state_root=self.state)

        proc = subprocess.run(
            [sys.executable, "-B", "-Xutf8", str(ROOT / "cm1b_install/project_context.py"),
             "--vault", str(self.vault), "--state-root", str(self.state), "--session-start", "--workspace", "."],
            cwd=str(repo_dir), capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Project Context: Kestrel", proc.stdout)

        # Sibling user hook inside SAME matcher preserved on uninstall!
        fake_home = self.root / "hook-home"
        cfg = fake_home / ".claude/settings.json"
        cmd_cm1b = session_hooks.build_session_start_command(self.vault)
        _write(cfg, json.dumps({
            "hooks": {"SessionStart": [{"matcher": "", "hooks": [
                {"type": "command", "command": "echo keep-me"},
                {"type": "command", "command": cmd_cm1b},
            ]}]}
        }))
        uninst = session_hooks.uninstall_session_hook("claude-code", home=fake_home)
        self.assertTrue(uninst["removed"])
        self.assertIn("keep-me", cfg.read_text(encoding="utf-8"))
        self.assertNotIn("project_context.py", cfg.read_text(encoding="utf-8"))

        # 4. `depends_on` does NOT put Loom's decision into Kestrel's active_decisions + strict ASCII JSON wire budget!
        for i in range(4):
            project_bindings.record_note_feedback(
                self.vault, f"wiki/projects/Kestrel.md", ["wrong", "outdated", "reversed", "wrong_project"][i],
                note="日本語テスト" * 25, state_root=self.state,
            )
        ctx = project_bindings.build_project_context(
            self.vault, project="wiki/projects/Kestrel.md", max_chars=400, compact=True, state_root=self.state,
        )
        self.assertEqual(ctx["active_decisions"], [])
        self.assertLessEqual(len(json.dumps(ctx)), 1600)

        # 5. Drive dry_run creates ZERO backup files + HTTP 429 raises QuotaExhaustedError!
        from cm1b_install import drive_maintenance
        from cm1b_install.maintenance_providers import QuotaExhaustedError, request_json
        from urllib.error import HTTPError

        tok = self.root / "tok.json"
        tok.write_text("{}", encoding="utf-8")
        drive_maintenance.save_drive_config(self.vault, "folder1234567890", tok, state_root=self.state)
        dry_drv = drive_maintenance.run_now(self.vault, dry_run=True, state_root=self.state)
        self.assertEqual(dry_drv["status"], "dry_run", dry_drv)
        self.assertEqual(list((self.state / "backups").rglob("*.zip")) if (self.state / "backups").exists() else [], [])

        with patch("cm1b_install.maintenance_providers.build_opener") as m_open:
            m_open.return_value.open.side_effect = HTTPError("https://example.test", 429, "Too Many Requests", {}, None)
            with self.assertRaises(QuotaExhaustedError):
                request_json("https://example.test")

    def test_gardener_batch_runs_repair_conflict_before_add_relation_and_promote(self):
        """Real-vault regression: repair_conflict must precede add_relation on the same note in one batch."""
        _write(
            self.vault / "wiki/decisions/Gateway Rule.md",
            "---\ntitle: Gateway Rule\ntype: decision\nstatus: active\n---\n\nAlways confirm before restart.\n",
        )
        _write(
            self.vault / "wiki/concepts/Ops Policy.md",
            "---\ntitle: Ops Policy\ntype: concept\nstatus: active\n---\n\nOperational rules and constraints.\n",
        )
        _write(
            self.vault / "Inbox/automatic-notes/Restart Confirm Note.md",
            "---\ntitle: Restart Confirm Note\ntype: decision\nstatus: active\nproject: \"[[Gateway Rule]]\"\n---\n\n"
            "Restart Confirm Note follows Ops Policy constraints before restarting services.\n",
        )
        before_snap = {p.relative_to(self.vault).as_posix(): p.read_bytes() for p in self.vault.rglob("*.md")}
        with vault_ops.bind_vault(self.vault):
            vault_ops.invalidate_entity_index(self.vault)
            plan = wiki_gardener.plan_garden(
                self.vault, mode="quick", include_promotions=True, include_conflict_repairs=True,
                force_rescan=True, state_root=self.state,
            )
            ops_for_src = [o for o in plan["operations"] if o["source_path"] == "Inbox/automatic-notes/Restart Confirm Note.md"]
            actions = [o["action"] for o in ops_for_src]
            self.assertIn("repair_conflict", actions)
            # Even if an LLM-style add_relation op is added to the same plan, phase ordering puts repair_conflict first!
            if "add_relation" not in actions:
                src_rev = ops_for_src[0]["source_rev"]
                src_sha = ops_for_src[0]["source_sha"]
                t_txt = (self.vault / "wiki/concepts/Ops Policy.md").read_text(encoding="utf-8")
                plans_file = wiki_gardener._gardener_dir(self.vault, self.state) / "garden-plans.json"
                pstore = json.loads(plans_file.read_text(encoding="utf-8"))
                pstore["plans"][0]["operations"].insert(0, {
                    "op_id": "op-synthetic-rel",
                    "packet_id": "pkt-test",
                    "topic_label": "Ops Policy",
                    "status": "pending",
                    "action": "add_relation",
                    "source_path": "Inbox/automatic-notes/Restart Confirm Note.md",
                    "source_title": "Restart Confirm Note",
                    "source_role": "decision",
                    "source_rev": src_rev,
                    "source_sha": src_sha,
                    "target_path": "wiki/concepts/Ops Policy.md",
                    "target_title": "Ops Policy",
                    "target_rev": vault_ops._text_rev(t_txt),
                    "target_link": "[[Ops Policy]]",
                    "verb": "relates_to",
                    "evidence": "Ops Policy constraints",
                    "rationale": "Related operational policy.",
                    "rejection_sig": "sig-test-rel",
                    "expected_after_sha": "",
                    "plan_date": "2026-12-27",
                    "diff_preview": "+relates_to [[Ops Policy]]",
                })
                plans_file.write_text(json.dumps(pstore), encoding="utf-8")
            applied = wiki_gardener.apply_garden_plan(self.vault, plan["plan_id"], state_root=self.state)
            self.assertEqual(applied["errors"], [], applied)
            self.assertGreaterEqual(applied["applied"], 2, applied)
            vault_ops.invalidate_entity_index(self.vault)
            self.assertEqual(vault_ops.vault_health()["curation"]["ownership_conflicts"]["count"], 0)
            undone = wiki_gardener.undo_garden_batch(self.vault, applied["batch_id"], apply=True, state_root=self.state)
            self.assertFalse(undone.get("error"), undone)
            after_undo = {p.relative_to(self.vault).as_posix(): p.read_bytes() for p in self.vault.rglob("*.md")}
            self.assertEqual(before_snap, after_undo)

    def test_gardener_same_stem_consolidation_self_link_and_alias_preview_match(self):
        """Astra edge-case regressions: unambiguous same-stem merged_into, no self-link bullet, alias-collision preview match."""
        _write(
            self.vault / "wiki/decisions/Atlas Retry Rule.md",
            "---\ntitle: Atlas Retry Rule\ntype: decision\nstatus: active\n---\n\n- Existing retry limit is 3.\n",
        )
        _write(
            self.vault / "Inbox/automatic-notes/Atlas Retry Rule.md",
            "---\ntitle: Atlas Retry Rule\ntype: decision\nstatus: active\n---\n\n"
            "- New backoff jitter is 200ms.\n\n## Related\n\n- [[Atlas Retry Rule]]\n",
        )
        _write(
            self.vault / "wiki/concepts/Ops Policy.md",
            "---\ntitle: Ops Policy\ntype: concept\nstatus: active\n---\n\nPrimary policy.\n",
        )
        _write(
            self.vault / "wiki/concepts/Shadow.md",
            "---\ntitle: Shadow\ntype: concept\nstatus: active\naliases:\n  - Ops Policy\n---\n\nAlias collider.\n",
        )
        with vault_ops.bind_vault(self.vault):
            vault_ops.invalidate_entity_index(self.vault)
            eidx = vault_ops.build_entity_index(self.vault)
            # 1. Alias collision link format matches vault_ops.update_note!
            self.assertEqual(
                wiki_gardener._format_link_for_eidx("wiki/concepts/Ops Policy.md", eidx["stem_counts"], eidx),
                "[[wiki/concepts/Ops Policy|Ops Policy]]",
            )
            # 2. Same-stem consolidation writes unambiguous path-qualified merged_into AND skips self-link bullet!
            plan = wiki_gardener.plan_garden(
                self.vault, mode="quick", include_promotions=True, force_rescan=True, state_root=self.state,
            )
            cons = next(o for o in plan["operations"] if o["action"] == "consolidate_note")
            self.assertEqual(cons["target_link"], "[[wiki/decisions/Atlas Retry Rule|Atlas Retry Rule]]")
            app = wiki_gardener.apply_garden_plan(self.vault, plan["plan_id"], state_root=self.state)
            self.assertEqual(app["errors"], [], app)
            src_after = (self.vault / "Inbox/automatic-notes/Atlas Retry Rule.md").read_text(encoding="utf-8")
            tgt_after = (self.vault / "wiki/decisions/Atlas Retry Rule.md").read_text(encoding="utf-8")
            self.assertIn('merged_into: "[[wiki/decisions/Atlas Retry Rule|Atlas Retry Rule]]"', src_after)
            self.assertIn("- New backoff jitter is 200ms.", tgt_after)
            self.assertNotIn("- [[Atlas Retry Rule]]", tgt_after)

    def test_astra_release_gate_all_p0_p1_p2_regressions(self):
        """Covers ALL Astra FIX-FIRST release-gate items: P0-01, P1-01..P1-05, P2-01..P2-04."""
        from cm1b_install import archive_maintenance as am

        # P0-01: Multilingual opt-out must block ALL Astra repros BEFORE any provider extraction!
        for phrase in (
            "Please do not save this. Atlas uses port 9000.",
            "Don't ever save this. Atlas uses port 9000.",
            "Please do not put this in memory. Atlas uses port 9000.",
            "Bunu hafızaya kaydetme. Atlas pazartesi yayımlanacak.",
            "Ne l’enregistre pas. Atlas utilise le port 9000.",
        ):
            with self.subTest(opt_out=phrase):
                self.assertTrue(am.explicit_opt_out([{"role": "user", "content": phrase}]), phrase)

        # P1-05: Cross-subject compound clauses & attached measurement units must be rejected!
        for turn, bad_fact in (
            ("Atlas uses port 9000 and Orion uses port 8080.", "Atlas uses port 8080"),
            ("Atlas uses port 9000, Orion uses port 8080.", "Atlas uses port 8080"),
            ("Atlas releases Monday and Orion releases Friday.", "Atlas releases Friday"),
            ("Atlas timeout is 30ms. Orion timeout is 80ms.", "Atlas timeout is 80ms"),
        ):
            with self.subTest(swap=turn):
                valid, rej = am.validate_proposals(
                    [{"title": "Swap Check", "type": "note", "facts": [bad_fact]}],
                    [{"role": "user", "content": turn}],
                )
                self.assertEqual(valid, [], f"Should reject {bad_fact} from {turn}")
        # Valid single-subject facts in compound clauses still pass!
        ok_valid, _ = am.validate_proposals(
            [{"title": "Valid Check", "type": "note", "facts": ["Atlas uses port 9000"]}],
            [{"role": "user", "content": "Atlas uses port 9000 and Orion uses port 8080."}],
        )
        self.assertEqual(len(ok_valid), 1)

        # P1-01: Shared secondary area (`Engineering`) MUST NOT allow cross-project consolidation!
        _write(self.vault / "wiki/projects/Project Alpha.md", "---\ntitle: Project Alpha\ntype: project\nstatus: active\n---\n\nAlpha.\n")
        _write(self.vault / "wiki/projects/Project Beta.md", "---\ntitle: Project Beta\ntype: project\nstatus: active\n---\n\nBeta.\n")
        _write(self.vault / "wiki/areas/Engineering.md", "---\ntitle: Engineering\ntype: area\nstatus: active\n---\n\nEng.\n")
        _write(
            self.vault / "wiki/decisions/Release schedule.md",
            "---\ntitle: Release schedule\ntype: decision\nstatus: active\nproject: \"[[Project Alpha]]\"\nparent: \"[[Engineering]]\"\n---\n\nAlpha ships Saturday.\n",
        )
        _write(
            self.vault / "Inbox/automatic-notes/Release schedule.md",
            "---\ntitle: Release schedule\ntype: decision\nstatus: active\nproject: \"[[Project Beta]]\"\nparent: \"[[Engineering]]\"\n---\n\nBeta ships on Tuesday.\n",
        )
        with vault_ops.bind_vault(self.vault):
            vault_ops.invalidate_entity_index(self.vault)
            p_x = wiki_gardener.plan_garden(self.vault, mode="quick", include_promotions=True, force_rescan=True, state_root=self.state)
            self.assertFalse(any(o["action"] == "consolidate_note" and o["target_path"] == "wiki/decisions/Release schedule.md" for o in p_x["operations"]))

        # P1-03: Root-level same-stem consolidation must write uniquely resolving relative `merged_into`!
        _write(self.vault / "Root Rule.md", "---\ntitle: Root Rule\ntype: decision\nstatus: active\n---\n\n- Canonical root rule.\n")
        _write(
            self.vault / "Inbox/automatic-notes/Root Rule.md",
            "---\ntitle: Root Rule\ntype: decision\nstatus: active\n---\n\n- Extra detail.\n\n- [[Root Rule#Rates|EU rate 19%]]\n",
        )
        with vault_ops.bind_vault(self.vault):
            vault_ops.invalidate_entity_index(self.vault)
            p_r = wiki_gardener.plan_garden(self.vault, mode="quick", include_promotions=True, force_rescan=True, state_root=self.state)
            c_op = next(o for o in p_r["operations"] if o["action"] == "consolidate_note" and o["target_path"] == "Root Rule.md")
            app_r = wiki_gardener.apply_garden_plan(self.vault, p_r["plan_id"], op_ids=[c_op["op_id"]], state_root=self.state)
            self.assertEqual(app_r["errors"], [], app_r)
            # P2-04: Logical ops = 1, physical writes = 2!
            self.assertEqual(app_r["applied_operations"], 1)
            self.assertEqual(app_r["applied_writes"], 2)
            # P1-03: merged_into resolves uniquely to Root Rule.md!
            vault_ops.invalidate_entity_index(self.vault)
            src_fm = knowledge_schema.parse_frontmatter_scalars((self.vault / "Inbox/automatic-notes/Root Rule.md").read_text(encoding="utf-8"))
            self.assertEqual(vault_ops.build_entity_index(self.vault)["graph"].resolve(src_fm["merged_into"], "Inbox/automatic-notes/Root Rule.md"), {"Root Rule.md"})
            # P1-04: Meaningful anchored & aliased link `- [[Root Rule#Rates|EU rate 19%]]` preserved!
            self.assertIn("[[Root Rule#Rates|EU rate 19%]]", (self.vault / "Root Rule.md").read_text(encoding="utf-8"))

        # P1-02: Combined preview hash catches post-plan alias collision BEFORE mutating disk!
        _write(self.vault / "wiki/decisions/Bad Parent.md", "---\ntitle: Bad Parent\ntype: decision\nstatus: active\n---\n\nBad.\n")
        _write(self.vault / "wiki/concepts/Backup Tools.md", "---\ntitle: Backup Tools\ntype: concept\nstatus: active\n---\n\nTools.\n")
        _write(
            self.vault / "Inbox/automatic-notes/Preview Guard Note.md",
            "---\ntitle: Preview Guard Note\ntype: decision\nstatus: active\nproject: \"[[Bad Parent]]\"\n---\n\nUses Backup Tools.\n",
        )
        with vault_ops.bind_vault(self.vault):
            vault_ops.invalidate_entity_index(self.vault)
            p_g = wiki_gardener.plan_garden(self.vault, mode="quick", include_conflict_repairs=True, force_rescan=True, state_root=self.state)
            rep_op = next(o for o in p_g["operations"] if o["source_path"] == "Inbox/automatic-notes/Preview Guard Note.md" and o["action"] == "repair_conflict")
            # Inject an approved add_relation targeting Backup Tools and compute combined_expected_after_sha!
            eidx_pre = vault_ops.build_entity_index(self.vault)
            t_bt = (self.vault / "wiki/concepts/Backup Tools.md").read_text(encoding="utf-8")
            rel_op = {
                "op_id": "op-p102-rel", "packet_id": "pkt-test", "topic_label": "Backup Tools", "status": "pending",
                "action": "add_relation", "source_path": "Inbox/automatic-notes/Preview Guard Note.md",
                "source_title": "Preview Guard Note", "source_role": "decision",
                "source_rev": rep_op["source_rev"], "source_sha": rep_op["source_sha"],
                "target_path": "wiki/concepts/Backup Tools.md", "target_title": "Backup Tools",
                "target_rev": vault_ops._text_rev(t_bt), "target_link": "[[Backup Tools]]",
                "verb": "relates_to", "evidence": "Uses Backup Tools.", "rationale": "Test.",
                "rejection_sig": "sig-p102-rel", "expected_after_sha": "", "plan_date": rep_op["plan_date"],
                "diff_preview": "+relates_to [[Backup Tools]]",
            }
            cdiff, csha = wiki_gardener.preview_combined_source_diff(
                self.vault, "Inbox/automatic-notes/Preview Guard Note.md", [rep_op, rel_op], eidx_pre, today=rep_op["plan_date"],
            )
            rep_op["combined_source_diff"] = rel_op["combined_source_diff"] = cdiff
            rep_op["combined_expected_after_sha"] = rel_op["combined_expected_after_sha"] = csha
            pfile = wiki_gardener._gardener_dir(self.vault, self.state) / "garden-plans.json"
            pstore = json.loads(pfile.read_text(encoding="utf-8"))
            for pl in pstore["plans"]:
                if pl["plan_id"] == p_g["plan_id"]:
                    pl["operations"] = [rep_op, rel_op]
            pfile.write_text(json.dumps(pstore), encoding="utf-8")
            # Introduce alias collision AFTER planning, leaving source & target unchanged!
            _write(self.vault / "wiki/concepts/Shadow Tools.md", "---\ntitle: Shadow Tools\ntype: concept\nstatus: active\naliases:\n  - Backup Tools\n---\n\nShadow.\n")
            vault_ops.invalidate_entity_index(self.vault)
            orig_pgn = (self.vault / "Inbox/automatic-notes/Preview Guard Note.md").read_bytes()
            div_res = wiki_gardener.apply_garden_plan(self.vault, p_g["plan_id"], state_root=self.state)
            self.assertEqual(div_res["applied"], 0, div_res)
            self.assertTrue(any("approved_preview_diverged" in str(e) for e in div_res.get("errors", [])), div_res)
            self.assertEqual((self.vault / "Inbox/automatic-notes/Preview Guard Note.md").read_bytes(), orig_pgn)
            # Remove alias collision and test P2-01 partial approval (repair only -> remaining rel marked stale & source rescannable!)
            (self.vault / "wiki/concepts/Shadow Tools.md").unlink()
            vault_ops.invalidate_entity_index(self.vault)
            part_res = wiki_gardener.apply_garden_plan(self.vault, p_g["plan_id"], op_ids=[rep_op["op_id"]], state_root=self.state)
            self.assertEqual(part_res["errors"], [], part_res)
            pstore_after = json.loads(pfile.read_text(encoding="utf-8"))
            pl_after = next(pl for pl in pstore_after["plans"] if pl["plan_id"] == p_g["plan_id"])
            rel_after = next(o for o in pl_after["operations"] if o["op_id"] == "op-p102-rel")
            self.assertEqual(rel_after["status"], "stale_after_partial_apply")

        # P2-03: Counted replacement must refuse projected expansion past _MAX_FILE_BYTES!
        _write(self.vault / "wiki/notes/Big Expand.md", "---\ntitle: Big Expand\ntype: note\n---\n\n" + ("X\n" * 2000))
        with vault_ops.bind_vault(self.vault):
            rev_big = vault_ops.read_note("wiki/notes/Big Expand.md")["rev"]
            big_res = vault_ops.replace_text("wiki/notes/Big Expand.md", "X\n", "Y" * 2000 + "\n", expected_rev=rev_big, expected_replacements=2000)
            self.assertIn("error", big_res)
            self.assertIn("max editable note size", big_res["error"])

    def test_astra_signoff_remaining_edge_cases_and_posix_mode(self):
        """Covers ALL Astra pre-release sign-off items: intervening opt-outs, shared project parent,
        partial/cross-date preview drift, diacritic aliases, intro-clause swaps, partial repair preflight, POSIX 0o600."""
        from cm1b_install import archive_maintenance as am

        # P0-01: Intervening words & French plural imperative opt-outs
        for phrase in (
            "Do not under any circumstances save this. Atlas uses port 9000.",
            "Ne l’enregistrez pas. Atlas utilise le port 9000.",
            "Bitte speichern Sie das nicht.",
        ):
            self.assertTrue(am.explicit_opt_out([{"role": "user", "content": phrase}]), phrase)

        # P1-05: Introductory clause + compound multi-subject value swap
        valid, _ = am.validate_proposals(
            [{"title": "Atlas Port Setting", "type": "note", "facts": ["Atlas uses port 8080"]}],
            [{"role": "user", "content": "In production, Atlas uses port 9000 and Orion uses port 8080."}],
        )
        self.assertEqual(valid, [])

        # P1-01: Distinct projects sharing a secondary parent PROJECT (`Platform`) must NOT consolidate!
        _write(self.vault / "wiki/projects/Platform.md", "---\ntitle: Platform\ntype: project\nstatus: active\n---\n\nShared.\n")
        _write(self.vault / "wiki/projects/AlphaX.md", "---\ntitle: AlphaX\ntype: project\nstatus: active\n---\n\nA.\n")
        _write(self.vault / "wiki/projects/BetaX.md", "---\ntitle: BetaX\ntype: project\nstatus: active\n---\n\nB.\n")
        _write(
            self.vault / "wiki/decisions/Deploy Policy.md",
            "---\ntitle: Deploy Policy\ntype: decision\nstatus: active\nproject: \"[[AlphaX]]\"\nparent: \"[[Platform]]\"\n---\n\nAlphaX deploys Monday.\n",
        )
        _write(
            self.vault / "Inbox/automatic-notes/Deploy Policy.md",
            "---\ntitle: Deploy Policy\ntype: decision\nstatus: active\nproject: \"[[BetaX]]\"\nparent: \"[[Platform]]\"\n---\n\nBetaX deploys Friday.\n",
        )
        with vault_ops.bind_vault(self.vault):
            vault_ops.invalidate_entity_index(self.vault)
            p_sp = wiki_gardener.plan_garden(self.vault, mode="quick", include_promotions=True, force_rescan=True, state_root=self.state)
            self.assertFalse(any(o["action"] == "consolidate_note" and o["target_path"] == "wiki/decisions/Deploy Policy.md" for o in p_sp["operations"]))

        # P1-04: Diacritic-sensitive display aliases (`[[Kar|Kâr]]`, `[[Resume|Résumé]]`) MUST be preserved!
        nb_kar, _, _, _ = wiki_gardener._compute_consolidation_plan(
            "---\ntitle: Kar\n---\n\n- [[Kar|Kâr]]\n- [[Kar]]\n",
            "---\ntitle: Kar\n---\n\nBase.\n",
            "[[Kar]]",
            today="2026-12-27",
        )
        self.assertIn("- [[Kar|Kâr]]", nb_kar)
        self.assertNotIn("- [[Kar]]", nb_kar)

        # P1-02 (cross-date & partial) + P2-02 (partial 1-of-2 repair preflight rejection)
        _write(self.vault / "wiki/decisions/BadP1.md", "---\ntitle: BadP1\ntype: decision\nstatus: active\n---\n\nB1.\n")
        _write(self.vault / "wiki/decisions/BadP2.md", "---\ntitle: BadP2\ntype: decision\nstatus: active\n---\n\nB2.\n")
        _write(self.vault / "wiki/concepts/Cible.md", "---\ntitle: Cible\ntype: concept\nstatus: active\n---\n\nTarget.\n")
        _write(
            self.vault / "Inbox/automatic-notes/Two Bad Parents.md",
            "---\ntitle: Two Bad Parents\ntype: decision\nstatus: active\nproject: \"[[BadP1]]\"\n---\n\n- part_of [[BadP2]]\n",
        )
        with vault_ops.bind_vault(self.vault):
            vault_ops.invalidate_entity_index(self.vault)
            p2 = wiki_gardener.plan_garden(self.vault, mode="quick", include_conflict_repairs=True, force_rescan=True, state_root=self.state)
            reps = [o for o in p2["operations"] if o["source_path"] == "Inbox/automatic-notes/Two Bad Parents.md" and o["action"] == "repair_conflict"]
            self.assertEqual(len(reps), 2)
            # Selecting only 1 of 2 repairs must fail dry-run preflight cleanly!
            dry_one = wiki_gardener.apply_garden_plan(self.vault, p2["plan_id"], op_ids=[reps[0]["op_id"]], dry_run=True, state_root=self.state)
            self.assertTrue(dry_one.get("preflight_failed"), dry_one)
            # Selecting BOTH repairs succeeds cleanly!
            both = wiki_gardener.apply_garden_plan(self.vault, p2["plan_id"], op_ids=[r["op_id"] for r in reps], state_root=self.state)
            self.assertEqual(both["errors"], [], both)

        # Cross-OS POSIX move_note creates destination with explicit 0o600 mode!
        _write(self.vault / "Inbox/Private Move Src.md", "---\ntitle: Private Move Src\ntype: note\n---\n\nSecret note.\n")
        seen_modes: list[int] = []
        orig_open = os.open

        def _spy_open(path, flags, mode=0o777):
            if str(path).endswith("Private Move Dst.md"):
                seen_modes.append(mode)
            return orig_open(path, flags, mode)

        with vault_ops.bind_vault(self.vault), patch("os.open", side_effect=_spy_open):
            mv_res = vault_ops.move_note("Inbox/Private Move Src.md", "wiki/notes/Private Move Dst.md")
            self.assertTrue(mv_res.get("moved"), mv_res)
        self.assertEqual(seen_modes, [0o600])

    def test_active_custom_statuses_and_self_confirmed_project_acronyms(self):
        """Custom active lifecycle statuses (e.g. private-release, in-progress) and self-confirmed acronyms route cleanly without false positives."""
        # 1. Lifecycle status normalization:
        #    - Confirmed active/released labels -> active everywhere (including Russian `активный`)
        #    - In-flight labels (`beta`, `wip`, `in-progress`, `alpha`, `dev`, `preview`, `building`) -> active ONLY for canonical homes, NEVER for decisions or supersession!
        #    - Punctuation-only (`_`), unknown, unconfirmed, inactive, arbitrary labels -> fail closed!
        for label in ("private-release", "live", "shipped", "yayında", "aktif", "активный", "publié"):
            self.assertEqual(knowledge_schema.effective_status(label), "active", label)
            self.assertEqual(knowledge_schema.effective_status(label, superseded=True), "superseded", label)
        for label in ("in-progress", "in progress", "in_progress", "beta", "alpha", "wip", "dev", "preview", "building", "en-cours"):
            self.assertEqual(knowledge_schema.effective_status(label, role="project", allow_in_flight=True), "active", label)
            self.assertNotEqual(knowledge_schema.effective_status(label, role="decision", allow_in_flight=True), "active", label)
            self.assertNotEqual(knowledge_schema.effective_status(label, role="project", allow_in_flight=False), "active", label)
        for label in ("_", "---", "unknown", "draft", "proposed", "pending-review", "archived", "merged", "superseded", "done", "banana"):
            self.assertNotEqual(knowledge_schema.effective_status(label, role="project", allow_in_flight=True), "active", label)

        # Verify in-flight/punctuation decisions CANNOT suppress an active predecessor via `supersedes`!
        _write(self.vault / "wiki/decisions/Old Sup Target.md", "---\ntitle: Old Sup Target\ntype: decision\nstatus: active\n---\n\nOld.\n")
        for bad_st in ("alpha", "beta", "wip", "dev", "preview", "building", "in-progress", "_"):
            _write(
                self.vault / "wiki/decisions/New Sup Candidate.md",
                f"---\ntitle: New Sup Candidate\ntype: decision\nstatus: {bad_st}\nsupersedes: \"[[Old Sup Target]]\"\n---\n\nNew.\n",
            )
            with vault_ops.bind_vault(self.vault):
                vault_ops.invalidate_entity_index(self.vault)
                g = vault_ops.build_entity_index(self.vault)["graph"]
                self.assertEqual(g.statuses["wiki/decisions/Old Sup Target.md"], "active", bad_st)
        (self.vault / "wiki/decisions/New Sup Candidate.md").unlink()
        (self.vault / "wiki/decisions/Old Sup Target.md").unlink()

        # 2. Project with `status: private-release` + confirmed acronym (`CMI`)
        _write(
            self.vault / "wiki/projects/Customer Migration Intelligence.md",
            "---\ntitle: Customer Migration Intelligence\ntype: project\ntags: [project, cmi]\nstatus: private-release\n---\n\nCMI analytics engine.\n",
        )
        # Unconfirmed multi-word project (`Global Analytics Platform` never mentions GAP)
        _write(
            self.vault / "wiki/projects/Global Analytics Platform.md",
            "---\ntitle: Global Analytics Platform\ntype: project\nstatus: in-progress\n---\n\nAnalytics workspace.\n",
        )
        # Lowercase parenthetical `(beta)` must NEVER become an auto-parenting acronym!
        _write(
            self.vault / "wiki/projects/Global Platform (beta).md",
            "---\ntitle: Global Platform (beta)\ntype: project\nstatus: active\n---\n\nPlatform.\n",
        )
        # Confirmed 3-letter acronym whose lowercase form is a real English word (`MAP` -> `Mobile Asset Portal`)
        _write(
            self.vault / "wiki/projects/Mobile Asset Portal.md",
            "---\ntitle: Mobile Asset Portal\ntype: project\ntags: [project, map]\nstatus: live\n---\n\nMAP sync layer.\n",
        )
        # NFD German project (`Mu\u0308ller Logistik Partner` -> `MLP`) + Turkish diacritic guard (`ASK` vs `AŞK`)
        _write(
            self.vault / "wiki/projects/Müller Logistik Partner.md",
            "---\ntitle: \"Mu\u0308ller Logistik Partner\"\ntype: project\ntags: [project, mlp]\nstatus: active\n---\n\nMLP logistics.\n",
        )
        _write(
            self.vault / "wiki/projects/Automated Sensor Kit.md",
            "---\ntitle: Automated Sensor Kit\ntype: project\ntags: [project, ask]\nstatus: active\n---\n\nASK telemetry.\n",
        )
        # Project with unverified alias flag + inline comment must NOT auto-parent via alias!
        _write(
            self.vault / "wiki/projects/Secret Unverified Proj.md",
            "---\ntitle: Secret Unverified Proj\ntype: project\ncm1b_alias_unverified: true # pending\naliases:\n  - ZQX\n---\n\nSecret.\n",
        )
        # Two competing projects sharing the same confirmed acronym (`NDC`)
        _write(
            self.vault / "wiki/projects/Nordic Data Core.md",
            "---\ntitle: Nordic Data Core\ntype: project\ntags: [project, ndc]\n---\n\nNDC pipeline.\n",
        )
        _write(
            self.vault / "wiki/projects/Network Delivery Console.md",
            "---\ntitle: Network Delivery Console\ntype: project\ntags: [project, ndc]\n---\n\nNDC console.\n",
        )
        # Workflow-qualified sub-projects must NOT steal unrelated `Hermes Gateway` decisions!
        _write(
            self.vault / "wiki/projects/Hermes Approval Workflow.md",
            "---\ntitle: Hermes Approval Workflow\ntype: project\nstatus: active\n---\n\nApproval workflow.\n",
        )
        _write(
            self.vault / "wiki/projects/Hermes desktop auxiliary model onay akışı PR çalışması.md",
            "---\ntitle: Hermes desktop auxiliary model onay akışı PR çalışması\ntype: project\nstatus: active\n---\n\nDesktop PR.\n",
        )

        # Two unowned CMI decisions (one with full name in body, one acronym-only in title & body)
        d1 = "Inbox/automatic-notes/CMI provider boundaries.md"
        d2 = "Inbox/automatic-notes/CMI interface and memory preferences.md"
        _write(self.vault / d1, "---\ntitle: CMI provider boundaries\ntype: decision\n---\n\nCustomer Migration Intelligence must stay provider-agnostic.\n")
        _write(self.vault / d2, "---\ntitle: CMI interface and memory preferences\ntype: decision\n---\n\nCMI should support Windows, macOS, and Linux.\n")
        _write(
            self.vault / "Inbox/automatic-notes/Hermes Gateway Restart Onay Kuralı.md",
            "---\ntitle: Hermes Gateway Restart Onay Kuralı\ntype: decision\n---\n\nGateway restart requires explicit user approval.\n",
        )

        with vault_ops.bind_vault(self.vault):
            vault_ops.invalidate_entity_index(self.vault)
            eidx = vault_ops.build_entity_index(self.vault)

            # CMI & NFD MLP resolve cleanly via exact entity, project_hint, and save_note(project="CMI")
            self.assertEqual(vault_ops.resolve_exact_entity(self.vault, "CMI", eidx=eidx)["path"], "wiki/projects/Customer Migration Intelligence.md")
            self.assertEqual(vault_ops.resolve_exact_entity(self.vault, "MLP", eidx=eidx)["path"], "wiki/projects/Müller Logistik Partner.md")
            self.assertEqual(knowledge_router.resolve_project_ref(self.vault, project_hint="CMI", eidx=eidx)["path"], "wiki/projects/Customer Migration Intelligence.md")
            saved = vault_ops.save_note("CMI Caching Decision", "CMI caches report outputs locally.", note_type="decision", project="CMI")
            self.assertTrue(saved.get("written"), saved)
            saved_rel = saved.get("saved") or saved.get("path")
            self.assertIn("[[Customer Migration Intelligence]]", (self.vault / saved_rel).read_text(encoding="utf-8"))

            # Unconfirmed `GAP` & unverified alias `ZQX` & lowercase `map` & `(beta)` must NOT resolve or auto-parent!
            self.assertEqual(vault_ops.resolve_exact_entity(self.vault, "GAP", eidx=eidx)["status"], "none")
            self.assertEqual(vault_ops.resolve_exact_entity(self.vault, "ZQX", eidx=eidx)["status"], "none")
            self.assertEqual(vault_ops.resolve_exact_entity(self.vault, "map", eidx=eidx)["status"], "none")
            lower_exact_prep = knowledge_router.prepare_write(self.vault, "A map of server zones.", title="map", note_type="note", eidx=eidx, track_usage=False)
            self.assertNotEqual(lower_exact_prep["recommendation"].get("action"), "update")
            beta_prep = knowledge_router.prepare_write(self.vault, "Beta testing checklist.", title="beta testing", note_type="decision", eidx=eidx, track_usage=False)
            self.assertIsNone(beta_prep["recommendation"].get("parent_path"))
            # Turkish `AŞK` must NEVER match ASCII `ASK` (neither confirmed acronym nor literal `ASK.md` stem)!
            _write(self.vault / "wiki/projects/ASK.md", "---\ntitle: ASK\ntype: project\nstatus: active\n---\n\nASK project.\n")
            vault_ops.invalidate_entity_index(self.vault)
            eidx_ask = vault_ops.build_entity_index(self.vault)
            ask_exact = knowledge_router.prepare_write(self.vault, "AŞK şiirleri listesi.", title="AŞK", note_type="note", eidx=eidx_ask, track_usage=False)
            self.assertNotEqual(ask_exact["recommendation"].get("action"), "update", ask_exact["recommendation"])
            (self.vault / "wiki/projects/ASK.md").unlink()
            vault_ops.invalidate_entity_index(self.vault)
            eidx = vault_ops.build_entity_index(self.vault)
            ask_prep = knowledge_router.prepare_write(self.vault, "AŞK şiirleri listesi.", title="AŞK notları", note_type="note", eidx=eidx, track_usage=False)
            self.assertNotEqual(ask_prep["recommendation"].get("parent_path"), "wiki/projects/Automated Sensor Kit.md")

            # Strict uppercase guard for short pure-alpha confirmed acronyms (`MAP` vs `map`/`Map`)
            lower_prep = knowledge_router.prepare_write(self.vault, "We have a map of server zones.", title="Map coverage review", note_type="decision", eidx=eidx, track_usage=False)
            self.assertNotEqual(lower_prep["recommendation"].get("parent_path"), "wiki/projects/Mobile Asset Portal.md")
            upper_prep = knowledge_router.prepare_write(self.vault, "MAP sync interval is 30 seconds.", title="MAP sync policy", note_type="decision", eidx=eidx, track_usage=False)
            self.assertEqual(upper_prep["recommendation"].get("parent_path"), "wiki/projects/Mobile Asset Portal.md")
            self.assertEqual(upper_prep["recommendation"].get("confidence"), "high")

            # Validator MUST reject beta project as supersession successor AND reject frontmatter-only/fabricated/parenthesized-(MAP)/roadmap evidence!
            _write(self.vault / "wiki/projects/Beta Next.md", "---\ntitle: Beta Next\ntype: project\nstatus: beta\n---\n\nBeta Next replaces Mobile Asset Portal.\n")
            vault_ops.invalidate_entity_index(self.vault)
            eidx_b = vault_ops.build_entity_index(self.vault)
            map_card = next(c for c in upper_prep["candidates"] if c["path"] == "wiki/projects/Mobile Asset Portal.md")
            sup_beta = knowledge_router.validate_routing_proposal(
                self.vault, {"action": "supersede", "target": "C1", "evidence": "Beta Next replaces Mobile Asset Portal."},
                {"C1": map_card}, "---\ntitle: Beta Next\ntype: project\nstatus: beta\n---\n\nBeta Next replaces Mobile Asset Portal.\n",
                source_rel="wiki/projects/Beta Next.md", source_role="project", require_evidence=True, eidx=eidx_b,
            )
            self.assertFalse(sup_beta["ok"], sup_beta)
            self.assertIn("inactive_supersession_endpoint", sup_beta["errors"])
            (self.vault / "wiki/projects/Beta Next.md").unlink()
            vault_ops.invalidate_entity_index(self.vault)
            eidx = vault_ops.build_entity_index(self.vault)

            fab_v = knowledge_router.validate_routing_proposal(
                self.vault, {"action": "link", "project": "C1", "evidence": "A MAP of local roads."},
                {"C1": map_card}, "---\ntitle: Road notes\n---\n\nA map of local roads.\n",
                source_rel="Inbox/road.md", source_role="note", require_evidence=True, eidx=eidx,
            )
            self.assertFalse(fab_v["ok"], fab_v)
            self.assertIn("evidence_unrelated_to_project_target", fab_v["errors"])
            # Parenthesized `(MAP)` title MUST NOT bypass case check against lowercase body!
            paren_card = {**map_card, "title": "Mobile Asset Portal (MAP)"}
            fab_paren = knowledge_router.validate_routing_proposal(
                self.vault, {"action": "link", "project": "C1", "evidence": "A map of local roads."},
                {"C1": paren_card}, "---\ntitle: Road notes\n---\n\nA map of local roads.\n",
                source_rel="Inbox/road.md", source_role="note", require_evidence=True, eidx=eidx,
            )
            self.assertFalse(fab_paren["ok"], fab_paren)
            # All-generic-word project title with `(MAP)` must STILL enforce strict acronym case & uniqueness (never short-circuit on empty target_toks)!
            _write(self.vault / "wiki/projects/Mobile App Project (ZQP).md", "---\ntitle: Mobile App Project (ZQP)\ntype: project\nstatus: active\n---\n\nZQP app.\n")
            vault_ops.invalidate_entity_index(self.vault)
            eidx_g = vault_ops.build_entity_index(self.vault)
            zqp_card = knowledge_router._note_metadata_card(self.vault, "wiki/projects/Mobile App Project (ZQP).md", source_role="note", eidx=eidx_g, match_reasons=[])
            zqp_low = knowledge_router.validate_routing_proposal(
                self.vault, {"action": "link", "project": "C1", "evidence": "A zqp of local roads."},
                {"C1": zqp_card}, "---\ntitle: Road notes\n---\n\nA zqp of local roads.\n",
                source_rel="Inbox/road.md", source_role="note", require_evidence=True, eidx=eidx_g,
            )
            self.assertFalse(zqp_low["ok"], zqp_low)
            zqp_up = knowledge_router.validate_routing_proposal(
                self.vault, {"action": "link", "project": "C1", "evidence": "ZQP sync runs hourly."},
                {"C1": zqp_card}, "---\ntitle: Sync notes\n---\n\nZQP sync runs hourly.\n",
                source_rel="Inbox/sync.md", source_role="note", require_evidence=True, eidx=eidx_g,
            )
            self.assertTrue(zqp_up["ok"], zqp_up)
            (self.vault / "wiki/projects/Mobile App Project (ZQP).md").unlink()
            vault_ops.invalidate_entity_index(self.vault)
            eidx = vault_ops.build_entity_index(self.vault)

            fm_only_v = knowledge_router.validate_routing_proposal(
                self.vault, {"action": "link", "project": "C1", "evidence": "tags: [MAP]"},
                {"C1": map_card}, "---\ntitle: MAP note\ntags: [MAP]\n---\n\nUnrelated prose without target.\n",
                source_rel="Inbox/fm_only.md", source_role="note", require_evidence=True, eidx=eidx,
            )
            self.assertFalse(fm_only_v["ok"], fm_only_v)
            rel_fm_only = knowledge_router.validate_routing_proposal(
                self.vault, {"action": "link", "relations": [{"verb": "part_of", "target": "C1", "evidence": "tags: [MAP]"}], "evidence": "Unrelated prose without target."},
                {"C1": map_card}, "---\ntitle: MAP note\ntags: [MAP]\n---\n\nUnrelated prose without target.\n",
                source_rel="Inbox/fm_only.md", source_role="note", require_evidence=True, eidx=eidx,
            )
            self.assertFalse(rel_fm_only["ok"], rel_fm_only)
            ev_road = wiki_gardener._extract_verbatim_evidence(
                "---\ntitle: Plan\n---\n\nThe roadmap covers Q3.\n\nMAP sync runs hourly.\n",
                "Mobile Asset Portal", extra_terms=("map",),
            )
            self.assertEqual(ev_road, "MAP sync runs hourly.")
            ev_road_only = wiki_gardener._extract_verbatim_evidence(
                "---\ntitle: Plan\n---\n\nThe roadmap covers Q3.\n",
                "Mobile Asset Portal", extra_terms=("map",),
            )
            self.assertEqual(ev_road_only, "")

            # Ambiguous acronym (`NDC`) explicitly routes to review & never auto-parents!
            amb_prep = knowledge_router.prepare_write(self.vault, "NDC retry limit is 3.", title="NDC retry policy", note_type="decision", eidx=eidx, track_usage=False)
            self.assertIsNone(amb_prep["recommendation"].get("parent_path"))
            self.assertEqual(amb_prep["recommendation"].get("action"), "review")
            self.assertTrue(amb_prep["recommendation"].get("requires_review"))

            # Multilingual negative/comparative titles & body-only mention never auto-parent!
            for neg_title in ("Alternatives to CMI", "No MAP integration", "No usar MAP", "MAP не нужен", "MAPを使わない", "Ne pas utiliser MAP"):
                neg_prep = knowledge_router.prepare_write(self.vault, f"Notes: {neg_title}.", title=neg_title, note_type="decision", eidx=eidx, track_usage=False)
                self.assertIsNone(neg_prep["recommendation"].get("parent_path"), neg_title)
                self.assertTrue(neg_prep["recommendation"].get("requires_review"), neg_title)
            body_prep = knowledge_router.prepare_write(self.vault, "Daily backup also archives CMI exports.", title="Nightly backup policy", note_type="decision", eidx=eidx, track_usage=False)
            self.assertIsNone(body_prep["recommendation"].get("parent_path"))
            self.assertTrue(body_prep["recommendation"].get("requires_review"))

            # Stem collision (`Inbox/MAP.md`) suppresses unique acronym key and forces review for BOTH `MAP sync` AND exact `MAP`,
            # while a literal canonical stem ("Deploy Policy") colliding only with an Inbox draft still enforces cross-project isolation!
            _write(self.vault / "Inbox/MAP.md", "---\ntitle: MAP\ntype: note\n---\n\nUnrelated scratch note.\n")
            vault_ops.invalidate_entity_index(self.vault)
            eidx_col = vault_ops.build_entity_index(self.vault)
            col_prep = knowledge_router.prepare_write(self.vault, "MAP sync interval is 30 seconds.", title="MAP sync policy", note_type="decision", eidx=eidx_col, track_usage=False)
            self.assertIsNone(col_prep["recommendation"].get("parent_path"), col_prep["recommendation"])
            self.assertEqual(col_prep["recommendation"].get("action"), "review")
            col_exact = knowledge_router.prepare_write(self.vault, "MAP overview notes.", title="MAP", note_type="note", eidx=eidx_col, track_usage=False)
            self.assertNotEqual(col_exact["recommendation"].get("action"), "update", col_exact["recommendation"])
            (self.vault / "Inbox/MAP.md").unlink()
            _write(self.vault / "wiki/projects/IsoAlpha.md", "---\ntitle: IsoAlpha\ntype: project\nstatus: active\n---\n\nAlpha.\n")
            _write(self.vault / "wiki/projects/IsoBeta.md", "---\ntitle: IsoBeta\ntype: project\nstatus: active\n---\n\nBeta.\n")
            _write(self.vault / "wiki/decisions/Iso Schedule.md", "---\ntitle: Iso Schedule\ntype: decision\nstatus: active\nproject: \"[[IsoAlpha]]\"\n---\n\nAlpha ships Monday.\n")
            _write(self.vault / "Inbox/automatic-notes/Iso Schedule.md", "---\ntitle: Iso Schedule\ntype: decision\nstatus: active\nproject: \"[[IsoBeta]]\"\n---\n\nBeta ships Tuesday.\n")
            vault_ops.invalidate_entity_index(self.vault)
            eidx_iso = vault_ops.build_entity_index(self.vault)
            iso_prep = knowledge_router.prepare_write(
                self.vault, "Beta ships Friday.", title="Iso Schedule", note_type="decision",
                project_hint="wiki/projects/IsoBeta.md", eidx=eidx_iso, track_usage=False,
            )
            self.assertEqual(iso_prep["recommendation"].get("action"), "review", iso_prep["recommendation"])
            self.assertEqual(iso_prep["recommendation"].get("reason"), "cross_project_exact_title_conflict")
            for tmp_rel in ("wiki/projects/IsoAlpha.md", "wiki/projects/IsoBeta.md", "wiki/decisions/Iso Schedule.md", "Inbox/automatic-notes/Iso Schedule.md"):
                (self.vault / tmp_rel).unlink()
            vault_ops.invalidate_entity_index(self.vault)
            eidx = vault_ops.build_entity_index(self.vault)

            # Workflow-qualified & multi-word sub-projects must NOT steal unrelated Hermes Gateway decision
            gw_prep = knowledge_router.prepare_write(
                self.vault, "Gateway restart requires explicit user approval.",
                title="Hermes Gateway Restart Onay Kuralı", note_type="decision", eidx=eidx, track_usage=False,
            )
            self.assertIsNone(gw_prep["recommendation"].get("parent_path"))

            # Deterministic Gardener links BOTH CMI decisions to `Customer Migration Intelligence.md` with zero false ops!
            plan = wiki_gardener.plan_garden(self.vault, mode="quick", force_rescan=True, state_root=self.state)
            cmi_ops = {o["source_path"]: o["target_path"] for o in plan["operations"] if o["action"] == "set_parent"}
            self.assertEqual(cmi_ops.get(d1), "wiki/projects/Customer Migration Intelligence.md", plan["operations"])
            self.assertEqual(cmi_ops.get(d2), "wiki/projects/Customer Migration Intelligence.md", plan["operations"])
            self.assertNotIn("Inbox/automatic-notes/Hermes Gateway Restart Onay Kuralı.md", cmi_ops)
            applied = wiki_gardener.apply_garden_plan(self.vault, plan["plan_id"], state_root=self.state)
            self.assertEqual(applied["errors"], [], applied)
            health = vault_ops.vault_health()["curation"]
            self.assertEqual(health["ownership_conflicts"]["count"], 0, health["ownership_conflicts"])

    def test_unresolved_vault_path_canonicalization_and_symlink_rejection(self) -> None:
        """Direct callers with non-canonical equivalent vault paths work without cache poisoning; symlinks stay rejected."""
        _write(self.vault / "index.md", "# Index\n\n## Wiki - projeler\n\n")
        _write(
            self.vault / "wiki/projects/PathNorm Project.md",
            "---\ntitle: PathNorm Project\ntype: project\nstatus: active\n---\n\nCanonical project.\n",
        )
        ws = self.root / "ws-pathnorm"
        ws.mkdir()
        project_bindings.add_binding(self.vault, ws, "wiki/projects/PathNorm Project.md", state_root=self.state)

        # 1. Construct a genuinely non-canonical equivalent path (`.` segment / Windows drive case or 8.3 short alias)
        # that resolves to `self.vault` with zero symlinked ancestors.
        raw_alias = self.vault / "." / ".." / self.vault.name
        if os.name == "nt":
            s_vault = str(self.vault)
            if len(s_vault) >= 2 and s_vault[1] == ":":
                flipped = (s_vault[0].lower() if s_vault[0].isupper() else s_vault[0].upper()) + s_vault[1:]
                raw_alias = Path(flipped)

        vault_ops.invalidate_entity_index(self.vault)
        self.assertEqual(vault_ops._canonical_vault_root(raw_alias), self.vault)
        self.assertEqual(
            vault_ops._resolve_in_vault(raw_alias, "wiki/projects/PathNorm Project.md"),
            self.vault / "wiki/projects/PathNorm Project.md",
        )
        # Cold cache from non-canonical path must NOT poison the warm cache for canonical callers!
        eidx_alias = vault_ops.build_entity_index(raw_alias)
        self.assertIn("wiki/projects/PathNorm Project.md", eidx_alias["by_path"])
        eidx_canon = vault_ops.build_entity_index(self.vault)
        self.assertIn("wiki/projects/PathNorm Project.md", eidx_canon["by_path"])
        # Direct bookkeeping and workspace resolution work identically through the non-canonical vault path.
        msg = vault_ops._add_index_entry(raw_alias, "wiki/projects/PathNorm Project.md", "Project entry")
        self.assertIn("added", msg.lower())
        resolved_ws = project_bindings.resolve_workspace(raw_alias, ws, state_root=self.state)
        self.assertIsNotNone(resolved_ws)
        self.assertEqual(resolved_ws["project_path"], "wiki/projects/PathNorm Project.md")

        # 2. Arbitrary symlink/junction vault root MUST be refused without poisoning the canonical cache!
        link_vault = self.root / "vault-link"
        linked_ok = False
        if os.name == "nt":
            res = subprocess.run(["cmd", "/c", "mklink", "/J", str(link_vault), str(self.vault)], capture_output=True)
            linked_ok = res.returncode == 0
        else:
            link_vault.symlink_to(self.vault, target_is_directory=True)
            linked_ok = True
        self.assertTrue(linked_ok)
        vault_ops.invalidate_entity_index(self.vault)
        self.assertIsNone(vault_ops._canonical_vault_root(link_vault))
        # Uncollapsed `symlink/..` traversal MUST also be refused before lexical abspath()!
        self.assertIsNone(vault_ops._canonical_vault_root(link_vault / ".." / self.vault.name))
        self.assertIsNone(vault_ops._resolve_in_vault(link_vault, "wiki/projects/PathNorm Project.md"))
        empty_idx = vault_ops.build_entity_index(link_vault)
        self.assertEqual(dict(empty_idx["by_path"]), {})
        # Canonical cache must still build cleanly afterward (not poisoned by rejected symlink call!).
        fresh_idx = vault_ops.build_entity_index(self.vault)
        self.assertIn("wiki/projects/PathNorm Project.md", fresh_idx["by_path"])
        self.assertIsNone(project_bindings.resolve_workspace(link_vault, ws, state_root=self.state))

        # 3. Redirected private state path MUST still be refused!
        link_state = self.root / "state-link"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link_state), str(self.state)], capture_output=True, check=True)
        else:
            link_state.symlink_to(self.state, target_is_directory=True)
        with self.assertRaises(ValueError):
            project_bindings.bindings_path(self.vault, state_root=link_state)
        with self.assertRaises(ValueError):
            wiki_gardener._gardener_dir(self.vault, state_root=link_state)

        # 4. Lock-guarded undo preconditions refuse stale recovery and stale latest-applied batches!
        _write(
            self.vault / "Inbox/automatic-notes/PathNorm Decision A.md",
            "---\ntitle: PathNorm Decision A\ntype: decision\ndate: 2026-12-27\n---\n\nPathNorm Project rule A.\n",
        )
        _write(
            self.vault / "Inbox/automatic-notes/PathNorm Decision B.md",
            "---\ntitle: PathNorm Decision B\ntype: decision\ndate: 2026-12-27\n---\n\nPathNorm Project rule B.\n",
        )
        vault_ops.invalidate_entity_index(self.vault)
        plan_a = wiki_gardener.plan_garden(self.vault, mode="quick", force_rescan=True, state_root=self.state)
        ops_a = [o["op_id"] for o in plan_a["operations"] if o["action"] == "set_parent"]
        self.assertGreaterEqual(len(ops_a), 2)
        res_first = wiki_gardener.apply_garden_plan(self.vault, plan_a["plan_id"], op_ids=[ops_a[0]], state_root=self.state)
        res_second = wiki_gardener.apply_garden_plan(self.vault, plan_a["plan_id"], op_ids=[ops_a[1]], state_root=self.state)
        self.assertEqual(res_first["applied"], 1)
        self.assertEqual(res_second["applied"], 1)
        # require_recovery=True refuses an already-applied batch under lock!
        rec_refused = wiki_gardener.undo_garden_batch(
            self.vault, res_second["batch_id"], apply=True, state_root=self.state, require_recovery=True,
        )
        self.assertIn("no longer pending recovery", rec_refused.get("error", ""))
        self.assertEqual(rec_refused["undone"], 0)
        # require_latest_applied=True refuses an older batch when a newer applied batch exists!
        stale_refused = wiki_gardener.undo_garden_batch(
            self.vault, res_first["batch_id"], apply=True, state_root=self.state, require_latest_applied=True,
        )
        self.assertIn("newer Gardener batch", stale_refused.get("error", ""))
        self.assertEqual(stale_refused["undone"], 0)
        # require_latest_applied=True succeeds cleanly for the actual newest applied batch!
        newest_ok = wiki_gardener.undo_garden_batch(
            self.vault, res_second["batch_id"], apply=True, state_root=self.state, require_latest_applied=True,
        )
        self.assertIsNone(newest_ok.get("error"))
        self.assertEqual(newest_ok["undone"], 1)


if __name__ == "__main__":
    unittest.main()
