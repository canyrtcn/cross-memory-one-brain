"""Integration checks using only disposable vaults and private state."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stdout
from datetime import date, timedelta
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from cm1b_install import archive_maintenance as archive, drive_maintenance, maintenance, maintenance_history
from cm1b_install import project_context, session_hooks, wiki_gardener as garden
from cm1b_install.maintenance_providers import ProviderSelection
from payload.mcp import knowledge_router as router, knowledge_schema as schema, project_bindings as pb
from payload.mcp import server, vault_ops as ops, vault_triage as triage
from payload.scripts import review_queue, vault_backup


class VaultTriageTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))).resolve()
        self.vault, self.state = self.root / "Garden (試験)", self.root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        stack.enter_context(patch.dict(os.environ, {
            "OBSIDIAN_VAULT_PATH": str(self.vault), "LOCALAPPDATA": str(self.root),
            "HOME": str(self.root), "USERPROFILE": str(self.root),
            "CODEX_HOME": str(self.root / ".codex"), "CLAUDE_CONFIG_DIR": str(self.root / ".claude"),
        }))
        stack.enter_context(patch.object(pb, "cm1b_state_root", return_value=self.state))
        stack.enter_context(patch.object(ops, "_lock_path", return_value=self.state / "vault.lock"))
        stack.enter_context(ops.bind_vault(self.vault))
        self.addCleanup(ops.invalidate_entity_index)
        self.project = "Projects/Atlas.md"
        self.note(self.project, "---\ntype: project\ntitle: Atlas\n---\n\nReference project.\n")

    def note(self, rel, text):
        target = self.vault / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode())
        return target

    def snapshot(self):
        return {f.relative_to(self.vault): (f.stat().st_mtime_ns, f.read_bytes())
                for f in self.vault.rglob("*") if f.is_file()}

    def digest(self):
        return triage.vault_triage(self.vault, state_root=self.state, home=self.root)

    def test_cold_triage_validates_root_per_pass_not_per_note(self):
        for i in range(12):
            self.note(f"Notes/{i}.md", f"# Note {i}\n")
        with patch.object(ops, "_canonical_vault_root", wraps=ops._canonical_vault_root) as validate:
            self.assertEqual(triage.scan_metadata(self.vault)["notes"], 13)
            self.assertLessEqual(validate.call_count, 2)
            validate.reset_mock()
            self.assertEqual(len(list(ops._iter_notes(self.vault))), 13)
            validate.assert_called_once_with(self.vault)

    def test_read_pass_rejects_redirected_parent_and_replaced_root(self):
        reader = ops._VaultReadRoot(self.vault)
        expected = self.vault / self.project
        self.assertEqual(ops._resolve_in_vault(reader, self.project), expected)
        # A redirect inside the vault would pass a containment-only check.
        moved = self.vault / "Moved"
        expected.parent.rename(moved)
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(expected.parent), str(moved)],
                           check=True, capture_output=True)
        else:
            expected.parent.symlink_to(moved, target_is_directory=True)
        self.assertIsNone(ops._resolve_in_vault(reader, self.project))
        self.vault.rename(self.root / "previous")
        self.note(self.project, "# Replacement\n")
        self.assertIsNone(ops._resolve_in_vault(reader, self.project))
        self.assertEqual(ops._resolve_in_vault(self.vault, self.project), expected)

    def test_delivery_metadata_direct_session_and_positive_ratings(self):
        before = self.snapshot()
        session = "private-session-marker"
        prompt = "private-message-marker"
        pb.record_note_feedback(self.vault, self.project, "useful")
        pb.record_note_feedback(self.vault, self.project, "useful", session=session)
        ctx = json.loads(server.obsidian_project_context(project=self.project, session=session))
        self.assertFalse(ctx["flagged_notes"])
        self.assertIn("useful", ctx["project"]["quality_advisory"])
        pb.record_note_feedback(self.vault, self.project, "duplicate", session=session)
        prep = json.loads(server.obsidian_prepare_write(prompt, title="Atlas", project_hint="Atlas", session=session))
        card = next(c for c in prep["candidates"] if c["path"] == self.project)
        self.assertEqual(card["surfaced_count"], 1)
        self.assertIn("duplicate", card["quality_advisory"])
        path = pb._usage_path(self.vault, self.state)
        usage = pb._read_usage(path)[pb._usage_key(self.project)]
        self.assertEqual(usage["count"], 2)
        self.assertTrue(usage["last_surfaced_at"])
        self.assertEqual(usage["session_hash"], pb.list_note_feedback(self.vault)[-1]["session_hash"])
        self.assertEqual(len(pb.list_note_feedback(self.vault)), 3)
        for private in (session, prompt, "Reference project", self.project):
            self.assertNotIn(private, path.read_text("utf-8"))
        self.assertNotIn(session, pb.note_feedback_path(self.vault).read_text("utf-8"))
        self.assertEqual(self.digest()["reviews"]["flagged"], 1)
        self.assertEqual(pb.clear_note_feedback(self.vault, self.project, flag="duplicate")["removed"], 1)
        self.assertEqual(self.digest()["reviews"]["flagged"], 0)
        self.assertEqual(before, self.snapshot())

    def test_atomic_bounded_usage_damaged_and_redirected_state(self):
        rel = "Cafe\u0301.md"
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda _: pb.record_surfacing(self.vault, [rel, "Café.md"]), range(12)))
        path = pb._usage_path(self.vault, self.state)
        self.assertEqual(pb._read_usage(path)[pb._usage_key(rel)]["count"], 12)
        with patch.object(pb, "_USAGE_LIMIT", 3):
            pb.record_surfacing(self.vault, [f"{i}.md" for i in range(7)])
            self.assertEqual(len(pb._read_usage(path)), 3)
        path.write_bytes(b"{")
        self.assertTrue(pb.build_project_context(self.vault, project=self.project)["bound"])
        self.assertEqual(path.read_bytes(), b"{")
        pb.record_surfacing(self.vault, [rel], state_root=self.vault / "private")
        self.assertFalse((self.vault / "private").exists())
        with self.assertRaises(ValueError):
            pb.record_note_feedback(self.vault, "../escape.md", "wrong")

    def test_unassigned_mcp_offers_bounded_verified_by_user_filenames_only(self):
        work = self.root / "RiverAtlas"
        work.mkdir()
        candidate = "Inbox/automatic-notes/RiverAtlas and Bay Portal.md"
        self.note(candidate, "PRIVATE BODY")
        self.note("wiki/projects/RiverAtlasExtra.md", "unrelated")
        self.note("wiki/projects/OtherRiverAtlas.md", "unrelated")
        self.note("wiki/projects/.RiverAtlas.md", "private")
        self.note("wiki/projects/RiverAtlas.md", "not an approved binding")
        self.note("Private/RiverAtlas.md", "private")
        before = self.snapshot()
        with patch.object(ops, "build_entity_index", side_effect=AssertionError), \
                patch.object(pb, "_detect_git_repo_info", side_effect=AssertionError), \
                patch.object(pb, "pending_drafts", side_effect=AssertionError):
            raw = server.obsidian_project_context(workspace=str(work), max_chars=400)
            result = json.loads(raw)
            recovery = result.pop("recovery")
            self.assertEqual(result, pb.build_project_context(self.vault, workspace=str(work)))
            self.assertFalse(result["bound"])
            self.assertEqual(recovery["unverified_paths"], ["wiki/projects/RiverAtlas.md", candidate])
            self.assertIn("obsidian_search", recovery["next_step"])
            self.assertNotIn("PRIVATE BODY", raw)
            self.assertNotIn(str(work), raw)
            self.assertEqual(pb.format_session_orientation(self.vault, work), "")
        self.assertEqual(before, self.snapshot())
        self.assertFalse(pb.list_bindings(self.vault))
        self.assertFalse(pb._usage_path(self.vault, self.state).exists())
        (self.root / "repo").mkdir()
        self.note("Projects/repo.md", "generic")
        for workspace in ("", "relative", str(work / "missing"), str(self.vault), str(self.root / "repo")):
            self.assertFalse(json.loads(server.obsidian_project_context(workspace=workspace))["recovery"]["unverified_paths"])
        for i in range(10):
            self.note(f"wiki/projects/RiverAtlas-{i}.md", "ambiguous")
        self.assertEqual(len(pb.unbound_candidates(self.vault, str(work), 1200)), 3)

    def test_unassigned_mcp_skips_linked_parents_and_files(self):
        work = self.root / "RiverAtlas"
        work.mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "projects").mkdir()
        (outside / "projects/RiverAtlas.md").write_bytes(b"outside")
        target = outside / "RiverAtlas.md"
        target.write_bytes(b"outside")
        try:
            (self.vault / "wiki").symlink_to(outside, target_is_directory=True)
            (self.vault / "Projects/RiverAtlas.md").symlink_to(target)
        except OSError:
            self.skipTest("Creating symbolic links is unavailable.")
        self.assertEqual(pb.unbound_candidates(self.vault, str(work), 1500), [])

    def test_no_unbound_work_and_no_count_for_elided_children(self):
        with patch.object(ops, "build_entity_index", side_effect=AssertionError), \
                patch.object(pb, "_detect_git_repo_info", side_effect=AssertionError), \
                patch.object(pb, "pending_drafts", side_effect=AssertionError):
            self.assertEqual(pb.format_session_orientation(self.vault, self.root), "")
            self.assertFalse(pb.build_project_context(self.vault, workspace=str(self.root))["bound"])
        self.assertFalse(pb._usage_path(self.vault, self.state).exists())
        title = "界" * 1800
        self.note(self.project, f"---\ntype: project\ntitle: {title}\n---\n文\n")
        self.note("Decision.md", '---\ntype: decision\nproject: "[[Atlas]]"\n---\nNever visible.\n')
        output = server.obsidian_project_context(project=self.project, max_chars=400)
        self.assertLessEqual(len(output), 1600)
        self.assertEqual(json.loads(output)["project"]["path"], self.project)
        self.assertNotIn("Decision.md", output)
        self.assertNotIn(pb._usage_key("Decision.md"), pb.quality_signals(self.vault))

    def test_priority_age_graph_and_read_only_surfaces(self):
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        self.note("Z.md", f"---\nreview_after: {yesterday}T10:00:00Z\n---\n[[Missing]]\n~~~\n[[Code]]\n~~~\n")
        self.note("A.md", "---\nreview_at: 2000-01-01\n---\n[[Café]]\n")
        self.note("Cafe\u0301.md", "孤立していない\n")
        self.note("Inbox/live-captures/foo.md", f"---\nstatus: captured\ndate: {yesterday}\n---\n")
        self.note("01 Posteingang/Item.md", "Draft\n")
        self.note("X.md", "---\nproject: Gone\n---\n")
        for folder in ("Journal", "01 Boards", "Dashboards", "日報", "Daily"):
            self.note(f"{folder}/ignore.md", "[[not counted]]\n")
        self.note("B.md", "---\nreview_after: 2020-02-31\n---\n")
        for name in ("One", "Two"):
            self.note(name + ".md", "storage cache pipeline isolated verification strategy\n")
        old = self.note("Old.md", "Old note\n")
        os.utime(old, (1000000000, 1000000000))
        review_queue.Queue(self.vault, root=self.state).add("Draft", "Private draft material", {"kind": "manual"})
        for name in ("A.md", "Z.md"):
            pb.record_note_feedback(self.vault, name, "outdated")
        pb.record_surfacing(self.vault, ["Z.md"])
        before = self.snapshot()
        result = self.digest()
        self.assertEqual(result, self.digest())
        self.assertEqual(result["reviews"]["sample"][0]["path"], "Z.md")
        self.assertEqual(result["reviews"]["overdue"], 2)
        self.assertEqual(result["reviews"]["stale"], 1)
        self.assertEqual(result["broken_links"]["count"], 1)
        self.assertEqual(result["consolidation_candidates"]["count"], 1)
        self.assertEqual(result["ownership_conflicts"]["count"], 1)
        self.assertNotIn("Cafe\u0301.md", result["orphans"]["sample"])
        self.assertFalse(any("ignore" in path for path in result["orphans"]["sample"]))
        self.assertEqual(result["inbox"]["count"], 3)
        self.assertEqual(result["inbox"]["drafts"], 1)
        self.assertEqual(result["inbox"]["live_captures"], 1)
        self.assertEqual(result["inbox"]["oldest_days"], 1)
        self.assertNotIn("Private draft material", json.dumps(result))
        self.assertEqual(json.loads(server.obsidian_vault_health(triage=True))["reviews"], result["reviews"])
        with redirect_stdout(StringIO()) as output:
            project_context.main(["--vault", str(self.vault), "--state-root", str(self.state), "triage"])
        self.assertEqual(json.loads(output.getvalue()), result)
        self.assertEqual(before, self.snapshot())

    def test_physical_recap_counted_patch_bom_crlf_and_exact_rollback(self):
        path = self.note("Test.md", "\ufeff# Document\r\n\r\nold\r\ntext\r\nold\r\ntext\r\n")
        before = path.read_bytes()
        rev = ops.read_note("Test.md")["rev"]
        for n, revision in ((0, rev), (1, rev), (3, rev), (2, "wrong"), (2, None), (True, rev)):
            self.assertIn("error", ops.replace_text("Test.md", "old", "new", expected_replacements=n, expected_rev=revision))
        self.assertEqual(path.read_bytes(), before)
        self.note("02 Tableros/X.md", "old old")
        self.assertIn("error", ops.replace_text("02 Tableros/X.md", "old", "new", expected_replacements=2,
                                                expected_rev=ops.read_note("02 Tableros/X.md")["rev"]))
        edit = json.loads(server.obsidian_replace_text("Test.md", "old\r\ntext", "new\ntext", rev, 2))
        self.assertEqual(edit["replacements"], 2)
        self.assertEqual(path.read_bytes(), before.replace(b"old", b"new"))
        row = self.digest()["recent_writes"][0]
        self.assertTrue(row["rollback_available"])
        self.assertIn("Test.md", row["paths"])
        self.assertEqual(row["operation"], edit["undo_operation"])
        after = path.read_bytes()
        path.write_bytes(after + b"external")
        self.assertFalse(self.digest()["recent_writes"][0]["rollback_available"])
        path.write_bytes(after)
        ops._write_history.rollback(self.vault, row["operation"], apply=True)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.digest()["recent_writes"][0]["status"], "already_before")

    def test_prewarm_reuse_invalidation_no_cursor_or_telemetry(self):
        note = self.note("Inbox/Atlas storage.md", "Atlas project secret excerpt\n")
        before = self.snapshot()
        with patch.object(garden, "plan_garden", side_effect=AssertionError), \
                patch.object(garden, "text_reply", side_effect=AssertionError):
            self.assertTrue(garden.prewarm_inventory(self.vault, state_root=self.state))
        path = triage.cache_path(self.vault, self.state)
        self.assertNotIn("secret excerpt", path.read_text("utf-8"))
        self.assertFalse(pb._usage_path(self.vault, self.state).exists())
        self.assertFalse((garden._gardener_dir(self.vault, self.state) / "gardener-state.json").exists())
        with patch.object(ops, "build_entity_index", side_effect=AssertionError):
            warm = garden.scan_inventory(self.vault, state_root=self.state)
            self.assertTrue(warm["packets"])
            self.assertEqual(self.digest()["inbox"]["count"], 1)
        self.assertEqual(before, self.snapshot())
        cold = garden.scan_inventory(self.vault, state_root=self.state, force_rescan=True)
        self.assertEqual(warm["packets"], cold["packets"])
        pb.record_note_feedback(self.vault, self.project, "wrong")
        self.assertEqual(self.digest()["reviews"]["flagged"], 1)
        stamp = note.stat().st_mtime_ns
        note.write_bytes(b"more contents")
        os.utime(note, ns=(stamp, stamp))
        self.assertIsNone(triage.cached_inventory(self.vault, self.state))
        self.assertTrue(garden.prewarm_inventory(self.vault, state_root=self.state))
        os.utime(note, ns=(stamp, stamp + 2_000_000_000))
        self.assertIsNone(triage.cached_inventory(self.vault, self.state))
        path.write_bytes(b"{")
        self.assertEqual(self.digest()["inbox"]["count"], 1)

    def test_maintenance_success_only_and_failure_isolation(self):
        sel = ProviderSelection("ollama", "fixture")
        args = {"source_clients": ["codex", "claude-code"], "state_root": self.state, "home": self.root}
        with patch.object(garden, "prewarm_inventory", side_effect=OSError) as warm:
            archive.run_configured_maintenance(self.vault, sel, **args, dry_run=True)
            archive._warm_after_success(self.vault, {"status": "completed_with_errors"}, self.state)
            warm.assert_not_called()
            result = archive.run_configured_maintenance(self.vault, sel, **args)
            self.assertEqual(result["status"], "completed")
            warm.assert_called_once_with(self.vault, state_root=self.state)

    def test_smart_review_keeps_each_sources_own_matches_and_requires_two_quotes(self):
        for i in range(9):
            self.note(f"Inbox/Case {i}.md", f"Case {i} testing an offline recorder.\n")
            # Every approved candidate needs a readable, non-private source.
            self.note(f"Topics/Case {i}.md",
                      '---\ntype: note\nproject: "[[Atlas]]"\n---\n\nOffline recorder test results.\n')
        self.note("Inbox/review/Draft.md", "Not approved for publication.\n")

        def prepare(*args, exclude_path, **kwargs):
            label = Path(exclude_path).stem
            self.assertNotEqual(label, "Draft")
            return {"recommendation": {}, "candidates": [
                {"path": f"Topics/{label}.md", "title": label, "role": "note",
                 "can_be_parent": False, "excerpt": "Offline recorder test results."},
                {"path": "Inbox/review/Draft.md", "title": "Draft", "can_be_parent": False},
                {"path": "Topics/Deleted.md", "title": "Deleted", "can_be_parent": False},
            ]}

        seen = []

        def answer(selection, messages, session):
            data = json.loads(messages[1]["content"])
            targets = {h["id"]: h["title"] for h in data["canonical_homes"]}
            self.assertLessEqual(len(targets), 6)
            self.assertNotIn("Draft", targets.values())
            self.assertNotIn("Deleted", targets.values())
            for src in data["sources"]:
                seen.append(src["title"])
                self.assertEqual([targets[t] for t in src["candidate_refs"]], [src["title"]])
            src = data["sources"][0]
            own = src["candidate_refs"][0]
            other = next(t for t in targets if t != own)
            op = dict(source=src["id"], action="add_relation", target=own,
                      evidence="testing an offline recorder", target_evidence="Offline recorder test results")
            return json.dumps({"operations": [
                dict(op, target=other), dict(op, target_evidence="invented quote"),
                dict(op, evidence="invented quote"),
            ]})

        before = self.snapshot()
        with patch.object(router, "prepare_write", side_effect=prepare), \
                patch.object(garden, "text_reply", side_effect=answer):
            plan = garden.plan_garden(self.vault, ProviderSelection("ollama", "fixture"),
                                      mode="ambiguous", state_root=self.state)
        self.assertEqual(sorted(seen), [f"Case {i}" for i in range(9)])
        self.assertFalse(plan["operations"])
        self.assertEqual({item["reason"] for item in plan["rejected_sample"]},
                         {"target_outside_source_candidates", "missing_target_evidence", "missing_source_evidence"})
        self.assertEqual(before, self.snapshot())

    def test_pending_move_skipped_only_while_content_matches(self):
        source = "Inbox/automatic-notes/Atlas release criteria.md"
        note = self.note(source, '---\ntitle: Atlas release criteria\ntype: decision\nstatus: active\nproject: "[[Atlas]]"\n---\n\nRequire a clean build.\n')

        def moves():
            plan = garden.plan_garden(self.vault, mode="quick", include_promotions=True, state_root=self.state)
            return [op["source_path"] for op in plan["operations"] if op["action"] == "promote_note"]

        self.assertEqual(moves(), [source])
        self.assertEqual(moves(), [])
        note.write_bytes(note.read_bytes() + b"Check the archive too.\n")
        ops.invalidate_entity_index()
        self.assertEqual(moves(), [source])

    def test_all_topic_groups_incremental_resume_and_quota(self):
        from threading import Event
        for i in range(129):
            self.note(f"Inbox/Atlas {i:03}.md", f"# Atlas {i}\nAtlas project note number {i}.\n")
        before = self.snapshot()
        sel = ProviderSelection("ollama", "fixture")
        stop = Event()
        sent = []

        def inspect(selection, packet, plan):
            sent.append([s["path"] for s in packet["sources"]])
            if len(sent) == 11:
                stop.set()
            return []

        def run(**options):
            return garden.plan_garden(self.vault, selection=sel, state_root=self.state, **options)

        with patch.object(router, "prepare_write", return_value={
            "candidates": [{"path": self.project, "title": "Atlas", "can_be_parent": True}],
            "protected_targets": [], "recommendation": {},
        }), patch.object(garden, "_llm_packet_ops", side_effect=inspect) as model:
            first = run(stop_ai=stop)
            self.assertEqual(first["model_disclosure"]["pause_reason"], "user")
            self.assertEqual(first["model_disclosure"]["deferred"], 6)
            def receipt():
                return garden.read_gardener_preferences(self.vault, state_root=self.state)["last_scan"]
            self.assertEqual(receipt()["deferred"], 6)
            second = run()
            self.assertEqual(second["model_disclosure"]["unchanged"], 11)
            self.assertEqual(len(sent), 17)
            self.assertTrue(all(1 <= len(group) <= 8 for group in sent))
            self.assertEqual(len({p for group in sent for p in group}), 129)
            self.assertEqual(run()["model_disclosure"]["packets_sent"], 0)
            before_preview = receipt()
            self.assertEqual(before_preview, dict(at=before_preview["at"], mode="semantic", suggestions=0,
                                                 requests=0, unchanged=17, warnings=0, deferred=0, filtered=0))
            self.assertFalse(garden.list_garden_plans(self.vault, state_root=self.state))
            self.assertEqual(run(force_rescan=True, max_packets=3, max_model_packets=1,
                                 dry_run=True)["model_disclosure"]["packets_sent"], 1)
            model.side_effect = garden.QuotaExhaustedError("quota")
            quota = run(force_rescan=True, dry_run=True)
            self.assertEqual(quota["model_disclosure"]["packets_sent"], 1)
            self.assertEqual(quota["model_disclosure"]["deferred"], 16)
            self.assertTrue(quota["errors"][0]["quota_exhausted"])
            self.assertEqual(receipt(), before_preview)
            run(force_rescan=True)
            self.assertEqual(receipt()["warnings"], 1)
            self.assertEqual(receipt()["deferred"], 16)
        self.assertEqual(before, self.snapshot())

    def test_consent_route_and_preview(self):
        sel = ProviderSelection("ollama", "fixture")
        save = garden.save_gardener_preferences
        save(self.vault, mode="ambiguous", ai_consented=True, state_root=self.state)
        def allowed(selection):
            return garden.read_gardener_preferences(self.vault, selection=selection, state_root=self.state)["ai_consented"]
        self.assertFalse(allowed(sel))
        save(self.vault, mode="ambiguous", route=sel.route, ai_consented=True, state_root=self.state)
        self.assertTrue(allowed(sel))
        self.assertFalse(allowed(ProviderSelection("ollama", "changed")))
        target = "# Atlas\n\n## 更新履歴\n\nExisting\n\n## Tail\n\nFinal\n"
        _, _, preview, _ = garden._compute_consolidation_plan("New fact", target, "[[Atlas]]", today="2025-02-01")
        self.assertEqual(preview.count("## 更新履歴"), 1)
        self.assertLess(preview.index("New fact"), preview.index("## Tail"))

    def test_hook_health_preservation_and_malformed_settings(self):
        config = self.root / ".codex/hooks.json"
        config.parent.mkdir()
        config.write_bytes(b'\xef\xbb\xbf{"hooks":{"SessionStart":{}}}')
        with self.assertRaises(ValueError):
            session_hooks.install_session_hook("codex", self.vault, home=self.root)
        self.assertEqual(self.digest()["session_start"]["codex"], "unavailable")
        config.write_bytes(b'\xef\xbb\xbf{"hooks":{"SessionStart":[{"hooks":[{"command":"echo project_context.py --session-start"}]}]}}')
        session_hooks.install_session_hook("codex", self.vault, home=self.root, script_path=self.root / "project_context.py")
        self.assertEqual(self.digest()["session_start"]["codex"], "stale_path")
        session_hooks.install_session_hook("codex", self.vault, home=self.root)
        self.assertEqual(self.digest()["session_start"]["codex"], "ready")
        session_hooks.uninstall_session_hook("codex", home=self.root)
        self.assertIn("echo project_context.py", config.read_text("utf-8"))

    def test_drive_deletions_preserved_times_history_and_comparison(self):
        path = self.note("Data.md", "data")
        with maintenance.backup_scope(self.vault, self.state / "backups"), redirect_stdout(StringIO()):
            zip_path, code = vault_backup.backup(include_profile_state=False)
            self.assertEqual(code, 0)
            self.assertTrue(drive_maintenance._archive_is_fresh(self.vault, zip_path))
            path.write_bytes(b"edit")
            os.utime(path, (1000000000, 1000000000))
            self.assertFalse(drive_maintenance._archive_is_fresh(self.vault, zip_path))
            path.unlink()
            self.assertFalse(drive_maintenance._archive_is_fresh(self.vault, zip_path))
        key = vault_backup.vault_id(self.vault)[:24]
        for kind, prefix, day in (("drive_backup", "drive", 1), ("local_backup", "vault", 2)):
            raw = {"status": "verified", "snapshot_created_at": f"2025-01-0{day}T00:00:00+00:00",
                   "snapshot_fresh": True, "finished_at": "2025-01-03T01:00:00+00:00"}
            receipt = self.state / f"cm1b-{prefix}-{key}" / "last-run.json"
            receipt.parent.mkdir()
            receipt.write_text(json.dumps(raw), encoding="utf-8")
            entry = maintenance_history.normalize_entry(kind, raw)
            self.assertIn("Fresh", maintenance_history.short_summary(entry))
            self.assertIn("güncel", maintenance_history.short_summary(entry, "tr"))
            self.assertIn("Local snapshot", "".join(x for x, _ in maintenance_history.detail_segments(entry)))
            entry["snapshot_fresh"] = False
            self.assertIn("Eski", maintenance_history.short_summary(entry, "tr"))
        self.assertFalse(self.digest()["backups"]["drive_covers_local"])

    def test_archive_source_guards_and_declared_values(self):
        self.assertTrue(archive.explicit_opt_out([{"role": "user", "content": "N’enregistre pas ça"}]))
        self.assertTrue(archive._value_contradicts("Atlas version v1.31.0", ["Atlas version v2.0.0. Orion version v1.31.0."]))
        self.assertTrue(archive._value_contradicts("Atlas uses port 1234", ["Atlas uses port forwarding."]))
        self.assertEqual(archive._non_question_clauses("候補ですか？確定です。"), "確定です。")
        self.assertNotIn("wrong", archive._confirmed_source_turns([
            {"role": "assistant", "content": "wrong"}, {"role": "assistant", "content": "right"},
            {"role": "user", "content": "yes"}]))
        messages = self.root / "message/session"
        messages.mkdir(parents=True)
        (messages / "msg.json").write_text(json.dumps({"role": "user", "id": "../other"}), encoding="utf-8")
        (self.root / "part").mkdir()
        (self.root / "other").mkdir()
        (self.root / "other/value.json").write_bytes(b'{"type":"text","text":"outside"}')
        self.assertEqual(archive._read_opencode_legacy_session(self.root, messages), [])
        self.assertFalse(archive._ordinary_source(self.root / "part", self.root / "other"))
        self.assertEqual(schema.review_date({"review_after": "2025-02-29"}), "")

    def test_unrelated_git_directory_does_not_spawn_and_orientation_counts_only_visible(self):
        workspace = self.root / "workspace"
        workspace.mkdir()
        pb.add_binding(self.vault, workspace, self.project, include_worktrees=False)
        other = self.root / "unrelated"
        (other / ".git").mkdir(parents=True)
        registry = pb.bindings_path(self.vault)
        data = json.loads(registry.read_bytes())
        data["bindings"][0].update(include_worktrees=True, git_common_key="a" * 64)
        pb._write_registry(registry, data)
        with patch.object(pb, "_detect_git_repo_info", side_effect=AssertionError):
            self.assertIsNone(pb.resolve_workspace(self.vault, other))
        for i in range(5):
            self.note(f"Policy {i}.md", '---\ntype: decision\nproject: "[[Atlas]]"\n---\n' + "x" * 125)
        text = pb.format_session_orientation(self.vault, workspace, max_chars=400, session="test")
        self.assertLessEqual(len(text), 400)
        signals = pb.quality_signals(self.vault)
        self.assertIn(pb._usage_key(self.project), signals)
        for i in range(5):
            name = f"Policy {i}.md"
            self.assertEqual(pb._usage_key(name) in signals, f"({name})" in text)

    def test_due_advisory_stale_state_and_multilingual_duplicates(self):
        self.note("Cache.md", "---\ntype: concept\nreview_after: 2000-01-01\n---\nCache details")
        self.note("2025-01-01.md", "Daily log\n")
        self.note("Old.md", "---\nstatus: stale\n---\nOld status\n")
        self.note("Gelen Kutusu/Draft.md", "---\nstatus: draft\n---\nDraft\n")
        self.note("設定.md", "既存の接続設定を変更した場合は再起動してください。")
        self.note("再起動.md", "既存の接続設定を変更した場合は再起動してください！")
        data = self.digest()
        self.assertEqual(data["reviews"]["stale"], 1)
        self.assertNotIn("2025-01-01.md", data["orphans"]["sample"])
        self.assertEqual(data["inbox"]["count"], 1)
        self.assertEqual(data["consolidation_candidates"]["count"], 1)
        cards = router.prepare_write(self.vault, "Cache details", title="Cache")["candidates"]
        self.assertIn("Review due", next(x for x in cards if x["path"] == "Cache.md")["quality_advisory"])
        self.assertEqual(archive._anchor_tokens("de\u0301cision"), archive._anchor_tokens("décision"))

    def test_malformed_feedback_and_redirected_source_fail_closed(self):
        path = pb.note_feedback_path(self.vault)
        path.parent.mkdir(parents=True)
        path.write_bytes(b'{"entries":[{}]}')
        with self.assertRaises(ValueError):
            pb.record_note_feedback(self.vault, self.project, "useful")
        self.assertEqual(path.read_bytes(), b'{"entries":[{}]}')
        self.assertTrue(pb.build_project_context(self.vault, project=self.project)["bound"])
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "fixture.md").write_text("## Änderungen\n", encoding="utf-8")
        redirect = self.vault / "Decisions"
        try:
            redirect.symlink_to(outside, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                raise
            # Exercise the same guard using a simulated Windows reparse attribute.
            with patch.object(ops, "_linked", return_value=True):
                self.assertFalse(archive._ordinary_source(self.root, outside / "fixture.md"))
            return
        self.assertFalse(archive._ordinary_source(self.vault, redirect / "fixture.md"))
        self.assertEqual(schema.discover_vault_profile(self.vault)["role_folders"].get("decision"), None)
        self.assertNotIn("fixture.md", json.dumps(self.digest()))

    def test_preview_rejects_changed_policy_and_interrupted_warm(self):
        with patch.object(ops, "protection_path", return_value=self.state / "policy.json"):
            self.assertTrue(garden.prewarm_inventory(self.vault, state_root=self.state))
            (self.state / "policy.json").write_text('{"protected_folders":["Projects"]}', encoding="utf-8")
            self.assertIsNone(triage.cached_inventory(self.vault, self.state))
            self.assertFalse(self.digest()["orphans"]["count"])
        with patch.object(triage, "cached_inventory", return_value=None), \
                patch.object(triage, "fingerprint", side_effect=[["a"], ["b"]]):
            self.assertFalse(garden.prewarm_inventory(self.vault, state_root=self.state))

    def test_closed_tool_count_and_standalone_server(self):
        for tool in ("obsidian_vault_health", "obsidian_project_context", "obsidian_replace_text", "obsidian_prepare_write"):
            model = server.mcp._tool_manager.get_tool(tool).fn_metadata.arg_model
            self.assertFalse(model.model_json_schema()["additionalProperties"])
            with self.assertRaises(ValueError):
                model.model_validate({"unsupported": True})
        self.assertEqual(len(server.mcp._tool_manager.list_tools()), 15)
        proc = subprocess.run([sys.executable, "-B", "-c",
                               "import server; print(server.obsidian_vault_health(triage=True))"],
                              cwd=Path(server.__file__).parent, capture_output=True, check=True, timeout=20)
        self.assertIn("reviews", json.loads(proc.stdout))


if __name__ == "__main__":
    unittest.main()
