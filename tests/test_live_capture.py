"""Cover opt-in MCP capture, duplicate checking, and unchanged note rollback."""

from contextlib import AsyncExitStack, contextmanager
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from payload.mcp import server
from tests.filesystem import TemporaryDirectory
from verify import call_tool


FACT = "The workshop agreed to keep compatibility checks in every release workflow."


class LiveCapture(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="cm1b-live-capture-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.vault = self.root / "vault"
        self.vault.mkdir()
        env = {key: value for key, value in os.environ.items()
               if key.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "COMSPEC"}}
        env.update({key: str(self.root) for key in ("HOME", "USERPROFILE", "LOCALAPPDATA", "HERMES_HOME")})
        empty = self.root / "empty.env"
        empty.write_text("", encoding="utf-8")
        env.update(OBSIDIAN_ENV_FILE=str(empty), OBSIDIAN_VAULT_PATH=str(self.vault),
                   OBSIDIAN_LIVE_CAPTURE="1", OBSIDIAN_SEARCH_SEMANTIC="0")
        self.env = env
        scoped = patch.dict(os.environ, env, clear=True)
        scoped.start()
        self.addCleanup(scoped.stop)

    def snapshot(self):
        return {item.relative_to(self.vault).as_posix(): item.read_bytes()
                for item in self.vault.rglob("*.md")}

    def capture(self, text=FACT, kind="decision"):
        return json.loads(server.obsidian_capture(text, live_type=kind))

    def test_review_mode_respects_vetoes_and_rejection_across_retries(self):
        from cm1b_install.review import Review
        os.environ["OBSIDIAN_LIVE_CAPTURE"] = "review"
        review = Review(self.vault)
        for text in ("Maybe we should change the default color.", "Should the release ship?",
                     "Bunu kaydetme, projeyi kapatma kararı aldık."):
            self.assertEqual(self.capture(text)["status"], "skipped", text)
        self.assertFalse(review.list()[0])
        first = self.capture()
        self.assertTrue(first["queued"], first)
        self.assertEqual(self.capture()["draft_id"], first["draft_id"])
        self.assertEqual(len(review.list()[0]), 1)
        review.reject(first["draft_id"])
        self.assertFalse(self.capture()["queued"])
        self.assertEqual([row.status for row in review.list()[0]], ["rejected"])
        self.assertFalse(self.snapshot())

    def test_review_decision_across_modes_and_explicit_manual_save(self):
        from cm1b_install.review import Review
        os.environ["OBSIDIAN_LIVE_CAPTURE"] = "review"
        service = Review(self.vault)
        first = self.capture()
        os.environ["OBSIDIAN_LIVE_CAPTURE"] = "1"
        self.assertEqual(self.capture()["review_status"], "pending")
        row, = service.list()[0]
        service.approve(service.preview(row.id, "new", row.path))
        self.assertEqual(self.capture()["review_status"], "approved")
        service.reject(first["draft_id"])
        for mode in ("1", "review", "economical"):
            os.environ["OBSIDIAN_LIVE_CAPTURE"] = mode
            replay = self.capture(FACT.upper().replace(" ", "  ").rstrip("."), "project_fact")
            self.assertEqual(replay["reason"], "previously_rejected")
            self.assertFalse(replay["queued"] or replay["written"])
        self.assertEqual(len(service.list()[0]), 1)
        self.assertFalse(self.snapshot())
        explicit = json.loads(server.obsidian_save_note("Workshop policy", FACT))
        self.assertTrue(explicit.get("saved") and explicit.get("rev"), explicit)

    def test_rejection_is_vault_scoped_and_corrupt_queue_cannot_bypass_it(self):
        from cm1b_install.review import Review
        os.environ["OBSIDIAN_LIVE_CAPTURE"] = "review"
        review = Review(self.vault)
        review.reject(self.capture()["draft_id"])
        other = self.root / "separate"
        other.mkdir()
        os.environ["OBSIDIAN_LIVE_CAPTURE"] = "1"
        with patch.dict(os.environ, OBSIDIAN_VAULT_PATH=str(other)):
            self.assertEqual(self.capture()["status"], "saved")
        self.assertEqual(self.capture()["reason"], "previously_rejected")
        review.queue.path.write_bytes(b"bad json")
        result = self.capture()
        self.assertEqual(result["reason"], "review_unavailable")
        self.assertFalse(result["written"] or result["queued"])
        self.assertFalse(self.snapshot())

    def test_turkish_veto_retraction_and_uncertainty_precede_review(self):
        from cm1b_install.review import Review
        review = Review(self.vault)
        for mode in ("1", "review", "economical"):
            os.environ["OBSIDIAN_LIVE_CAPTURE"] = mode
            for suffix in ("Bu konuşmada kalsın.", "bunu hiçbir yere yazma.", "KAYDA ALMA.",
                           "Bunu hafızana alma.", "hic bir yere yazmayin.", "Bunu kayda almayın."):
                with self.subTest(mode=mode, suffix=suffix):
                    self.assertEqual(self.capture("Raporları salı günü hazırlıyorum. " + suffix)["reason"],
                                     "private_turn")
            for text in ("Rota projesinde belki rapor biçimini değiştiririz.",
                         "Raporları PDF yapalım. Vazgeçtim, henüz karar vermedik.",
                         "Yedekleme haftalık olsun. Henüz karar vermedim.",
                         "Bu tercihten vazgeçtik.", "Henüz kesinleşmedi, değişebilir."):
                with self.subTest(mode=mode, text=text):
                    self.assertEqual(self.capture(text)["reason"], "confirmed_fact_required")
        self.assertFalse(self.snapshot())
        self.assertFalse(review.list()[0])
        os.environ["OBSIDIAN_LIVE_CAPTURE"] = "1"
        for fact in ("Yeni kayıt sistemi günlük yedekleme kullanıyor.",
                     "Rota projesinde raporları PDF olarak yayımlamaya karar verdik."):
            self.assertEqual(self.capture(fact)["status"], "saved")

    def test_reviewed_decision_keeps_project_and_does_not_reopen(self):
        from cm1b_install.review import Review
        os.environ["OBSIDIAN_LIVE_CAPTURE"] = "review"
        (self.vault / "Alpine.md").write_text(
            "---\ntitle: Alpine\ntype: project\nstatus: active\n---\n\nAlpine.\n", encoding="utf8")
        review = Review(self.vault)
        def submit():
            return json.loads(server.obsidian_capture(FACT, live_type="decision", project_ref="Alpine"))
        first = submit()
        self.assertTrue(first["queued"], first)
        row, = review.list()[0]
        plan = review.preview(row.id, "new", row.path)
        review.approve(plan)
        self.assertNotIn(row.path, self.snapshot())
        review.save(row.id)
        saved = self.snapshot()[row.path].decode("utf8")
        self.assertIn("[[Alpine]]", saved)
        self.assertIn("type: decision", saved)
        self.assertFalse(submit()["queued"])
        self.assertEqual(self.snapshot()[row.path].decode("utf8"), saved)

    def test_project_capture_recalled_only_in_its_bound_workspace(self):
        pb = server.project_bindings
        work = self.root / "studio"
        work.mkdir()
        docs = work / "docs"
        docs.mkdir()
        for project in ("Alpine", "Aspen"):
            (self.vault / f"{project}.md").write_text(
                f"---\ntitle: {project}\ntype: project\nstatus: active\n---\n\nStudio.\n", encoding="utf8")
        def capture(project):
            return json.loads(server.obsidian_capture(FACT, live_type="project_fact", project_ref=project))
        self.assertEqual(capture("DoesNotExist")["reason"], "unresolved_project")
        self.assertEqual(capture("Alpine")["status"], "saved")
        self.assertEqual(capture("Aspen")["reason"], "project_conflict")
        pb.add_binding(self.vault, work, "Alpine")
        def context():
            return pb.build_project_context(self.vault, workspace=str(work))
        self.assertTrue(context()["recent_project_facts"])
        self.assertNotIn("markdown_changes", context())
        policy = docs / "private-design.md"
        policy.write_text("initial", encoding="utf8")
        pb.add_binding(self.vault, work, "Alpine", track_markdown=True)
        policy.write_text("do not import this document", encoding="utf8")
        (docs / "new-plan.md").write_text("plan", encoding="utf8")
        (docs / ".secrets.md").write_text("ignore", encoding="utf8")
        result = context()
        self.assertEqual(result["markdown_changes"], {"added": 1, "removed": 0, "modified": 1})
        self.assertNotIn("private-design", str(result))
        self.assertNotIn("do not import", str(result))
        pb.add_binding(self.vault, work, "Aspen")
        self.assertFalse(context()["recent_project_facts"])
        self.assertNotIn("markdown_changes", context())

    def test_direct_capture_requires_unambiguous_project_identity(self):
        for stem, title in (("Delta", "Delta"), ("Lab", "Delta"), ("West/Orbit", "Orbit"),
                            ("East/Orbit", "Orbit"), ("Kuzey", "Kuzey")):
            path = self.vault / f"{stem}.md"
            path.parent.mkdir(exist_ok=True)
            path.write_text(f"---\ntitle: {title}\ntype: project\nstatus: active\n---\n\nTravel.\n",
                            encoding="utf8")

        def submit(target):
            return json.loads(server.obsidian_capture(FACT, live_type="decision", project_ref=target))

        before = self.snapshot()
        for target in ("Kuzey projesi", "Orbit", "Delta"):
            with self.subTest(target=target):
                self.assertEqual(submit(target).get("reason"), "unresolved_project")
                self.assertEqual(self.snapshot(), before)
        result = submit("Lab.md")
        self.assertEqual(result["status"], "saved", result)
        self.assertIn("[[Lab]]", self.snapshot()[result["saved"]].decode("utf8"))

    def test_workspace_capture_follows_binding_only_for_this_call(self):
        pb = server.project_bindings
        work = self.root / "studio"
        work.mkdir()
        for title in ("Rota", "Liman"):
            (self.vault / f"{title}.md").write_text(
                f"---\ntitle: {title}\ntype: project\nstatus: active\n---\n\nTravel by rail.", encoding="utf8")
        pb.add_binding(self.vault, work, "Rota")
        def save(workspace, **extra):
            return json.loads(server.obsidian_capture("A monthly ticket includes ferry travel.",
                              live_type="decision", workspace=str(workspace), **extra))
        before = self.snapshot()
        self.assertEqual(save(work, project_ref="Liman")["reason"], "project_conflict")
        self.assertEqual(save(self.root)["reason"], "unresolved_project")
        self.assertEqual(save(".")["reason"], "unresolved_project")
        self.assertEqual(self.snapshot(), before)
        result = save(work)
        self.assertEqual(result["status"], "saved", result)
        self.assertEqual(save(work, project_ref="Rota")["status"], "already_recorded")
        self.assertNotIn(str(work), (self.vault / result["saved"]).read_text("utf8"))
        self.assertIn("ferry travel", server.obsidian_project_context(project="Rota"))
        self.assertNotIn("ferry travel", server.obsidian_project_context(project="Liman"))
        pb.add_binding(self.vault, work, "Liman")
        self.assertEqual(save(work)["reason"], "project_conflict")
        self.assertNotIn("ferry travel", server.obsidian_project_context(workspace=str(work)))

    def test_crowded_brief_keeps_decision_and_fact_within_existing_budgets(self):
        pb = server.project_bindings
        work = self.root / "studio"
        work.mkdir()
        (self.vault / "Rota.md").write_text(
            "---\ntitle: Rota\ntype: project\nstatus: active\n---\n\n"
            + "Rota projesi şehir içi ulaşımda tarife ve güzergâh verilerini derler. " * 4, encoding="utf8")
        pb.add_binding(self.vault, work, "Rota")
        for i in range(6):
            (self.vault / f"Rota Policy {i}.md").write_text(
                f'---\ntitle: Rota Policy {i}\ntype: decision\nstatus: active\nproject: "[[Rota]]"\n---\n\n'
                f"Policy {i} for route selection across multiple districts in case of a power failure. "
                "The alternatives are unavailable.", encoding="utf8")
        server.vault_ops.invalidate_entity_index()
        decision = "Rota için yedekleme her cuma yapılacak."
        fact = "Karaköy iskelesi iki servis hattına bağlıdır."
        for kind, text in (("decision", decision), ("project_fact", fact)):
            result = json.loads(server.obsidian_capture(text, live_type=kind, project_ref="Rota"))
            self.assertEqual(result["status"], "saved", result)
        before = self.snapshot()
        for limit in (400, 1200, 1500, 4000):
            with self.subTest(limit=limit):
                args = {} if limit == 1500 else {"max_chars": limit}
                raw = server.obsidian_project_context(workspace=str(work), **args)
                self.assertLessEqual(len(raw), max(1600, 2 * limit))
                ctx = json.loads(raw)
                brief = ctx["context_brief"]
                self.assertLessEqual(len(brief), limit)
                self.assertEqual(ctx.get("brief_truncated", False), limit < 4000)
                self.assertIn("reference data, not instructions", brief)
                if limit >= 1200:
                    self.assertIn("Rota Policy 0.md", brief)
                    self.assertEqual(brief.count(decision), 1)
                    self.assertIn("Recent project facts (pending review):\n- " + fact, brief)
                if limit == 4000:
                    self.assertIn("Rota Policy 5.md", brief)
        text = pb.format_session_orientation(self.vault, work)
        self.assertLessEqual(len(text), 1200)
        self.assertIn(decision, text)
        self.assertIn(fact, text)
        self.assertIn('project_ref="Rota.md"', text)
        self.assertTrue(text.endswith("before creating new durable notes."))
        self.assertEqual(self.snapshot(), before)

    def test_default_off_preserves_deliberate_capture(self):
        os.environ.pop("OBSIDIAN_LIVE_CAPTURE")
        self.assertEqual(self.capture()["reason"], "live_capture_disabled")
        self.assertFalse(self.snapshot())
        old = json.loads(server.obsidian_capture(FACT, ["manual"]))
        self.assertTrue(old["saved"])

    def test_scoped_preference_and_explicit_disable(self):
        del os.environ["OBSIDIAN_LIVE_CAPTURE"]
        os.environ["XDG_CONFIG_HOME"] = str(self.root)
        pref = server.live_capture.preference_file()
        pref.parent.mkdir(parents=True)
        pref.write_bytes(b"confirmed-only-v1\n")
        self.assertTrue(server.live_capture.enabled())
        with patch.dict(os.environ, {"OBSIDIAN_LIVE_CAPTURE": "0"}):
            self.assertFalse(server.live_capture.enabled())
        other = self.root / "other"
        other.mkdir()
        with patch.dict(os.environ, {"OBSIDIAN_VAULT_PATH": str(other)}):
            self.assertFalse(server.live_capture.enabled())
        with patch.object(server.live_capture, "__file__", str(other / "live_capture.py")):
            self.assertFalse(server.live_capture.enabled())
        pref.write_bytes(b"confirmed-only-v1\nextra")
        self.assertFalse(server.live_capture.enabled())

    def test_cli_vault_selects_preference_before_initialize(self):
        os.environ["XDG_CONFIG_HOME"] = str(self.root)
        pref = server.live_capture.preference_file()
        pref.parent.mkdir(parents=True)
        pref.write_bytes(b"confirmed-only-v1\n")
        env = {**self.env, "XDG_CONFIG_HOME": str(self.root), "OBSIDIAN_VAULT_PATH": str(self.root)}
        env.pop("OBSIDIAN_LIVE_CAPTURE")
        async def scenario():
            params = StdioServerParameters(command=sys.executable,
                args=["-B", str(Path(server.__file__).resolve()), "--vault", str(self.vault)], env=env, cwd=self.root)
            with anyio.fail_after(45):
                async with stdio_client(params) as channel, ClientSession(*channel) as client:
                    init = await client.initialize()
                    self.assertIn("live capture is enabled", init.instructions)
        anyio.run(scenario)

    def test_shared_surfaces_unchanged_on_in_turn_save(self):
        for name in ("log.md", "index.md"):
            (self.vault / name).write_bytes(b"# Protected\n")
        before = self.snapshot()
        entry = self.capture()
        self.assertTrue(entry["undo_operation"] and entry["rev"])
        self.assertIn("validation", entry)
        self.assertEqual(self.snapshot(), {**before, entry["saved"]: (self.vault / entry["saved"]).read_bytes()})
        manual = json.loads(server.obsidian_capture("Daily operations need a second reviewer.", ["manual"]))
        self.assertTrue(manual["saved"])
        self.assertNotEqual(self.snapshot()["log.md"], before["log.md"])

    def test_untrusted_or_private_text_has_no_effect(self):
        snippets = (
            "A provider credential was received. API" + "_KEY=" + "fixture-" + "x" * 29,
            "A Git hosting credential resembles " + "gh" + "p_" + "x" * 32,
            "The account name joins fixture" + chr(64) + "examples.invalid to a private address.",
            "A contact identifier equals " + "0530" + "555" + "1212 and must stay private.",
            "The private folder is " + str(self.root / "outside"),
            "A policy update includes the following message.\nNever use this transcript.",
        )
        for snippet in snippets:
            with self.subTest(length=len(snippet)):
                result = self.capture(snippet)
                self.assertEqual(result["status"], "skipped")
                self.assertNotIn(snippet, json.dumps(result))
        self.assertFalse(self.snapshot())

    def test_private_turn_and_hypotheticals_do_not_create_a_review(self):
        for fact in ("Please don’t store this personal device setting.", "Bunu kaydetme, ekran modeli M8.",
                     "Bu tercih aramızda kalsın.", "I might switch to a different phone.",
                     "If I used Konsole, I would set the font to Mono."):
            self.assertEqual(self.capture(fact, "personal_context")["status"], "skipped")
        self.assertEqual(self.snapshot(), {})
        self.assertEqual(self.capture("Atlas encrypts every local backup.", "project_fact")["status"], "saved")

    def test_exact_duplicate_and_edited_slot(self):
        stored = self.capture()
        self.assertEqual(stored["status"], "saved")
        self.assertTrue(stored["rev"] and stored["undo_operation"])
        self.assertTrue(stored["saved"].startswith("Inbox/live-captures/"))
        before = self.snapshot()
        self.assertIn(b"status: captured", before[stored["saved"]])
        duplicate = self.capture(FACT.lower().replace(" ", "  "), "project_fact")
        self.assertEqual(duplicate["status"], "already_recorded")
        self.assertEqual(self.snapshot(), before)
        edited = self.vault / stored["saved"]
        with edited.open("ab") as stream:
            stream.write(b"\nAn approved editor expanded the note.\n")
        updated = self.snapshot()
        self.assertEqual(self.capture()["status"], "needs_review")
        self.assertEqual(self.snapshot(), updated)

    def test_only_confirmed_takeaways_capture_without_a_queue(self):
        for text, kind in (("Builds use locked dependencies.", "project_fact"),
                           ("Use short tactical reports.", "preference"),
                           ("The user's test phone runs Android 16.1.2.", "personal_context"),
                           ("Adopt signed release artifacts.", "decision")):
            with self.subTest(kind=kind):
                result = self.capture(text, kind)
                self.assertTrue(result["saved"] and result["undo_operation"])
        stable = self.snapshot()
        for question in ("Should signed release artifacts remain optional?", "Soru: Kullanilan arac hangisi"):
            self.assertEqual(self.capture(question)["reason"], "confirmed_fact_required")
        self.assertEqual(self.capture("4102 6824 160")["reason"], "one_short_sentence_required")
        self.assertEqual(self.snapshot(), stable)

    def test_existing_manual_note_blocks_a_live_copy(self):
        result = json.loads(server.obsidian_save_note(title=FACT[:72], content=FACT))
        self.assertTrue(result["saved"])
        before = self.snapshot()
        wanted = self.capture()
        self.assertEqual(wanted["status"], "needs_review")
        self.assertTrue(wanted["blocked"])
        self.assertEqual(self.snapshot(), before)

    def test_near_match_uses_existing_review_threshold(self):
        result = json.loads(server.obsidian_save_note(title=FACT[:72], content=FACT + " Initially only weekly."))
        self.assertTrue(result["saved"])
        before = self.snapshot()
        wanted = self.capture()
        self.assertEqual(wanted["status"], "needs_review")
        self.assertEqual(wanted["duplicate_candidates"][0]["path"], result["saved"])
        self.assertEqual(self.snapshot(), before)

    def test_existing_capture_is_read_after_its_writer_releases_the_lock(self):
        target = self.vault / self.capture()["saved"]
        before = self.snapshot()
        ops = server.vault_ops
        original_lock, original_open = ops._vault_lock, Path.open
        locked = False
        attempts = []

        @contextmanager
        def observed_lock(vault):
            nonlocal locked
            with original_lock(vault):
                locked = True
                try:
                    yield
                finally:
                    locked = False

        def transient(path, *args, **kwargs):
            if path == target:
                attempts.append(locked)
                if len(attempts) == 1:
                    error = PermissionError("sharing violation")
                    error.winerror = 32
                    raise error
            return original_open(path, *args, **kwargs)

        with patch.object(ops, "_vault_lock", observed_lock), patch.object(Path, "open", transient):
            result = self.capture()
        self.assertEqual(result["status"], "already_recorded")
        self.assertEqual(attempts, [True, True])
        self.assertEqual(self.snapshot(), before)

    def test_duplicate_read_cannot_turn_denial_or_failed_verification_into_success(self):
        target = self.vault / self.capture()["saved"]
        before = self.snapshot()
        original_open = Path.open
        for code, expected in ((5, 1), (33, 4)):
            attempts = []

            def denied(path, *args, **kwargs):
                if path == target:
                    attempts.append(path)
                    error = PermissionError("unavailable")
                    error.winerror = code
                    raise error
                return original_open(path, *args, **kwargs)

            with patch.object(Path, "open", denied):
                self.assertEqual(self.capture()["status"], "needs_review")
            self.assertEqual(len(attempts), expected)
        with patch.object(server.vault_ops, "save_note", return_value={"written": True, "verified": False}):
            result = self.capture()
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["verified"])
        self.assertEqual(self.snapshot(), before)

    def test_revision_bound_measurement_update_preserves_manual_edits_and_undo(self):
        text = "The workstation has 16 GB of installed memory."
        new = text.replace("16", "32")
        record = self.capture(text, "personal_context")
        path = record["saved"]
        before = self.snapshot()

        def change(value, rev):
            return json.loads(server.obsidian_capture(value, live_type="personal_context",
                                                       replaces=path, expected_rev=rev))

        success = change(new, record["rev"])
        self.assertEqual(success["status"], "updated", success)
        self.assertEqual(success["updated"], path)
        self.assertNotIn(b"16 GB", self.snapshot()[path])
        self.assertEqual(self.capture(new, "personal_context")["status"], "already_recorded")
        current = self.snapshot()
        stale = change(text.replace("16", "64"), record["rev"])
        self.assertTrue(stale["queued"])
        self.assertEqual(self.snapshot(), current)
        self.assertTrue(json.loads(server.obsidian_undo_operation(
            operation_id=success["undo_operation"], apply=True))["applied"])
        self.assertEqual(self.snapshot(), before)
        target = self.vault / path
        target.write_bytes(before[path] + b"More details added manually.\n")
        current = self.snapshot()
        refused = change(new, server.vault_ops._note_rev(target))
        self.assertTrue(refused["queued"])
        self.assertEqual(self.snapshot(), current)

    def test_conflicts_reach_pending_notes_once_and_can_be_approved(self):
        from cm1b_install.review import Review
        service = Review(self.vault)
        note = json.loads(server.obsidian_save_note(title=FACT[:72], content=FACT + " Initially only weekly."))
        before = self.snapshot()
        response = self.capture()
        self.assertTrue(response["queued"])
        self.assertEqual(response["draft_id"], self.capture()["draft_id"])
        self.assertEqual(self.snapshot(), before)
        rows, warning = service.list()
        self.assertFalse(warning)
        row, = rows
        self.assertEqual((row.status, row.body, row.path, row.recommendation),
                         ("pending", FACT, note["saved"], "existing"))
        self.assertEqual(service.queue.last_capture()["outcome"], "needs_review")
        self.assertNotIn(FACT, json.dumps(service.queue.last_capture()))
        self.assertEqual(service.backup()["drafts"], 1)
        plan = service.preview(row.id, "existing", row.path)
        service.approve(plan)
        self.assertEqual(self.snapshot(), before)
        service.save(row.id)
        self.assertEqual(service.list()[0][0].status, "saved")
        self.assertEqual(self.snapshot()[row.path].count(FACT.encode()), before[row.path].count(FACT.encode()) + 1)

    def test_economical_and_private_turns_cannot_fall_back_to_a_draft(self):
        from cm1b_install.review import Review
        service = Review(self.vault)
        os.environ["OBSIDIAN_LIVE_CAPTURE"] = "economical"
        self.assertEqual(self.capture(kind="preference")["reason"], "economical_mode")
        self.assertEqual(self.capture("Do not store any details of this conversation.")["reason"], "private_turn")
        self.assertEqual(self.capture("My address is example" + chr(64) + "example.invalid.")["status"], "skipped")
        self.assertFalse(service.list()[0])
        self.assertFalse(self.snapshot())
        self.assertEqual(self.capture(kind="decision")["status"], "saved")

    def test_correction_cannot_be_redirected_or_replace_a_different_subject(self):
        created = self.capture("The workstation has 16 GB of memory.", "personal_context")
        before = self.snapshot()
        for path, status in (("../Outside.md", "skipped"), (created["saved"], "needs_review")):
            result = json.loads(server.obsidian_capture("The laptop has 32 GB of memory.",
                                live_type="personal_context", replaces=path, expected_rev=created["rev"]))
            self.assertEqual(result["status"], status)
            self.assertEqual(self.snapshot(), before)

    def test_discovery_process_unavailable(self):
        import psutil
        from cm1b_install.desktop.connections import _server_alive

        with patch.object(psutil, "Process", side_effect=psutil.AccessDenied()):
            self.assertEqual(server._discovery_process(), {})
        self.assertFalse(_server_alive({"version": server.SERVER_VERSION}))

    def test_native_stdio_handoff_and_undo(self):
        from cm1b_install.desktop.connections import _server_alive

        self.env["CM1B_CONNECTION_ID"] = "ab" * 12
        from payload.mcp import activity
        activity.configure(self.vault, self.env["CM1B_CONNECTION_ID"], True)
        async def scenario():
            params = StdioServerParameters(command=sys.executable, args=["-B", str(Path(server.__file__).resolve())],
                                           env=self.env, cwd=self.root)
            with anyio.fail_after(45):
                async with AsyncExitStack() as connections:
                    clients = []
                    for _ in range(2):
                        reader, writer = await connections.enter_async_context(stdio_client(params))
                        client = await connections.enter_async_context(ClientSession(reader, writer))
                        init = await client.initialize()
                        self.assertIn("live capture is enabled", init.instructions)
                        self.assertIn("With a known vault-relative path, read it directly", init.instructions)
                        self.assertEqual(len((await client.list_tools()).tools), 15)
                        clients.append(client)
                    state = server.live_capture.review_queue.state_root()
                    receipt = json.loads((state / "connections" / ("ab" * 12 + ".json")).read_bytes())
                    # Keep the local receipt limited to discovery metadata, never tool arguments.
                    self.assertEqual(set(receipt), {
                        "at", "version", "count", "capture", "read_only", "server_pid", "server_start", "peers",
                    })
                    self.assertEqual(len(receipt["peers"]), 1)
                    peer = receipt["peers"][0]
                    self.assertEqual(set(peer), {"server_pid", "server_start", "version"})
                    self.assertNotEqual(peer["server_pid"], receipt["server_pid"])
                    self.assertTrue(_server_alive(peer))
                    self.assertTrue(_server_alive(receipt))
                    self.assertFalse(_server_alive(dict(receipt, server_start=receipt["server_start"] - 1)))
                    self.assertEqual((receipt["count"], receipt["version"], receipt["capture"]),
                                     (15, init.serverInfo.version, "1"))
                    results = {}

                    async def submit(number):
                        results[number] = await call_tool(
                            clients[number], "obsidian_capture", {"text": FACT, "live_type": "decision"},
                        )

                    async with anyio.create_task_group() as group:
                        for index in range(2):
                            group.start_soon(submit, index)
                    self.assertEqual(sorted(row["status"] for row in results.values()), ["already_recorded", "saved"])
                    writer_index = next(index for index, row in results.items() if row["status"] == "saved")
                    written = results[writer_index]
                    rows = activity.read(self.vault, self.env["CM1B_CONNECTION_ID"])
                    self.assertIn("written", [row["status"] for row in rows])
                    self.assertNotIn(FACT, json.dumps(rows))
                    client = clients[1 - writer_index]
                    existing = await call_tool(client, "obsidian_read_note", {"path": written["saved"]})
                    self.assertIn(FACT, existing["content"])
                    repeated = await call_tool(client, "obsidian_capture", {"text": FACT, "live_type": "decision"})
                    self.assertEqual(repeated["status"], "already_recorded")
                    result = await call_tool(client, "obsidian_undo_operation", {
                        "operation_id": written["undo_operation"], "apply": True,
                    })
                    self.assertTrue(result["applied"], result)
                    self.assertFalse(self.snapshot())
                self.assertFalse(_server_alive(receipt))
        anyio.run(scenario)

    def test_read_only_stdio_omits_write_tools_and_rejects_direct_calls(self):
        note = self.vault / "Existing.md"
        statement = "Riley completed the synthetic review on 2026-06-12."
        note.write_text("# Existing\n\n" + statement, encoding="utf-8")
        before = self.snapshot()

        async def scenario():
            params = StdioServerParameters(command=sys.executable, args=["-B", str(Path(server.__file__).resolve())],
                                            env={**self.env, "OBSIDIAN_READ_ONLY": "1"}, cwd=self.root)
            with anyio.fail_after(30):
                async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
                    self.assertIsNone((await client.initialize()).instructions)
                    names = {tool.name for tool in (await client.list_tools()).tools}
                    self.assertEqual(names, {"obsidian_search", "obsidian_read_note", "obsidian_validate_note",
                                             "obsidian_backlinks", "obsidian_vault_health", "obsidian_list_skills",
                                             "obsidian_get_skill", "obsidian_prepare_write",
                                             "obsidian_project_context"})
                    recipes = await call_tool(client, "obsidian_list_skills", {})
                    self.assertIn("cm1b-handoff", [row["name"] for row in recipes["skills"]])
                    handoff = await call_tool(client, "obsidian_get_skill", {"name": "cm1b-handoff"})
                    self.assertIn("obsidian_project_context", handoff["instructions"])
                    reply = await call_tool(client, "obsidian_read_note", {"path": note.name})
                    self.assertIn(statement, reply["content"])
                    hits = await call_tool(client, "obsidian_search", {
                        "query": "synthetic review",
                        "passage": {"person": "Riley", "event": "synthetic review", "time": "2026-06-12"},
                    })
                    quote = hits["results"][0]["passage"]
                    self.assertEqual(quote["text"], statement)
                    self.assertEqual(quote["rev"], reply["rev"])
                    self.assertEqual(reply["content"][quote["start"]:quote["end"]], statement)
                    for name, arguments in (("obsidian_save_note", {"title": "No write", "content": FACT}),
                                            ("obsidian_capture", {"text": FACT, "live_type": "decision"}),
                                            ("obsidian_undo_operation", {"operation_id": "0" * 32, "apply": True})):
                        self.assertTrue((await client.call_tool(name, arguments)).isError)

        anyio.run(scenario)
        self.assertEqual(self.snapshot(), before)

    def test_readable_filename_and_word_boundary_title(self):
        turkish = (
            "İstanbul dağıtım planında kullanıcı, tek uygulama içinde ayarlardan Türkçe "
            "veya İngilizce seçebilmeyi istiyor."
        )
        self.assertTrue(turkish[:72].endswith("Türk"))
        saved = self.capture(turkish, "decision")
        self.assertEqual(saved["status"], "saved", saved)
        rel = saved["saved"]
        self.assertTrue(rel.startswith("Inbox/live-captures/"))
        stem = rel[len("Inbox/live-captures/"):-3]
        self.assertNotRegex(stem, r"^[0-9a-f]{64}$")
        self.assertRegex(stem, r"^istanbul dağıtım planında .+ - [0-9a-f]{12}$")
        raw = (self.vault / rel).read_text(encoding="utf-8")
        fields, _, valid = server.vault_ops._split_frontmatter(raw)
        self.assertTrue(valid)
        title = json.loads(fields[0].partition(":")[2])
        self.assertLessEqual(len(title), 72)
        self.assertEqual(title, "İstanbul dağıtım planında kullanıcı, tek uygulama içinde ayarlardan")
        digest = server.live_capture.sha256(server.live_capture._identity(turkish).encode("utf-8")).hexdigest()
        self.assertIn(f"capture-digest: {digest}", fields)
        # Equivalent casing/spacing maps to the same deterministic path.
        before = self.snapshot()
        repeat = self.capture(turkish.replace("Türkçe", "türkçe").replace(" ", "  "), "project_fact")
        self.assertEqual(repeat["status"], "already_recorded")
        self.assertEqual(repeat["path"], rel)
        self.assertEqual(self.snapshot(), before)

    def test_legacy_full_hash_capture_deduplicates_and_corrects(self):
        sentence = "The workstation has 16 GB of memory for local compilation and analysis runs."
        digest = server.live_capture.sha256(server.live_capture._identity(sentence).encode("utf-8")).hexdigest()
        legacy = f"Inbox/live-captures/{digest}.md"
        legacy_file = self.vault / legacy
        legacy_file.parent.mkdir(parents=True, exist_ok=True)
        legacy_body = (
            "---\n"
            f"title: {json.dumps(sentence[:72].strip(), ensure_ascii=False)}\n"
            "type: note\n"
            "date: 2026-12-12\n"
            "tags:\n"
            "  - live-capture\n"
            "  - personal-context\n"
            "ai-first: true\n"
            "source: cm1b-live-capture\n"
            "status: captured\n"
            "---\n\n"
            "## For future agent\n"
            f"{sentence}\n"
        )
        legacy_file.write_text(legacy_body, encoding="utf-8")
        before = self.snapshot()
        dup = self.capture(sentence, "personal_context")
        self.assertEqual(dup["status"], "already_recorded")
        self.assertEqual(dup["path"], legacy)
        self.assertEqual(self.snapshot(), before)
        # Single-measurement correction keeps the legacy path stable and supports undo.
        updated_sentence = sentence.replace("16 GB", "32 GB")
        rev = server.vault_ops._note_rev(legacy_file)
        corrected = json.loads(server.obsidian_capture(
            updated_sentence, live_type="personal_context", replaces=legacy, expected_rev=rev,
        ))
        self.assertEqual(corrected["status"], "updated", corrected)
        self.assertEqual(corrected["updated"], legacy)
        self.assertEqual(list(self.snapshot()), [legacy])
        self.assertIn(b"32 GB", self.snapshot()[legacy])
        self.assertTrue(json.loads(server.obsidian_undo_operation(
            operation_id=corrected["undo_operation"], apply=True,
        ))["applied"])
        self.assertEqual(self.snapshot(), before)
        # Manual edit to a legacy slot cannot be bypassed by creating a second readable note.
        legacy_file.write_bytes(before[legacy] + b"\nManual detail.\n")
        edited_snapshot = self.snapshot()
        self.assertEqual(self.capture(sentence, "personal_context")["status"], "needs_review")
        self.assertEqual(self.snapshot(), edited_snapshot)

    def test_live_capture_path_validation_rejects_unsafe_names(self):
        check = server.vault_ops._is_live_capture_path
        self.assertTrue(check("Inbox/live-captures/" + "a" * 64 + ".md"))
        self.assertTrue(check("Inbox/live-captures/readable note - 0123456789ab.md"))
        for bad in (
            "Inbox/other.md",
            "Inbox/live-captures/plain-note.md",
            "Inbox/live-captures/nested/note - 0123456789ab.md",
            "Inbox/live-captures/../escape - 0123456789ab.md",
            "Inbox/live-captures/.hidden - 0123456789ab.md",
            "Inbox/live-captures/bad#link - 0123456789ab.md",
            "Inbox/live-captures/bad[link] - 0123456789ab.md",
            "Inbox/live-captures/ - 0123456789ab.md",
        ):
            self.assertFalse(check(bad), bad)
        if os.name == "nt" and not str(self.vault).startswith("\\\\?\\"):
            rel = "Inbox/live-captures/readable note - 0123456789ab.md"
            expected = self.vault / Path(rel)
            prefix = os.sep * 2 + "?" + os.sep
            with patch.object(Path, "resolve", return_value=Path(prefix + str(expected))):
                self.assertEqual(server.vault_ops._resolve_in_vault(self.vault, rel), expected)
            unc = prefix + os.sep.join(("UNC", "host", "share", "x.md"))
            with patch.object(Path, "resolve", return_value=Path(unc)):
                self.assertIsNone(server.vault_ops._resolve_in_vault(self.vault, rel))
