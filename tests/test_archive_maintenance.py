"""Verify CM1B's portable, zero-seal archive maintenance engine and its 3 built-in gates."""
import json
from pathlib import Path
import sqlite3
import time
import unittest
from unittest.mock import patch

from cm1b_install import archive_maintenance as am
from cm1b_install.maintenance_providers import ProviderSelection
from payload.scripts.review_queue import Queue
from tests.filesystem import TemporaryDirectory


def _init_state_db(db_path: Path, sessions: list[tuple[str, str, list[tuple[str, str]]]]) -> None:
    con = sqlite3.connect(db_path)
    try:
        con.executescript(
            """
            CREATE TABLE sessions (
                id TEXT PRIMARY KEY,
                title TEXT,
                source TEXT,
                message_count INTEGER,
                started_at REAL,
                ended_at REAL,
                last_activity_at REAL
            );
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT,
                role TEXT,
                content TEXT,
                timestamp REAL
            );
            """
        )
        now = time.time()
        for sid, source, msgs in sessions:
            con.execute(
                "INSERT INTO sessions (id, title, source, message_count, started_at, last_activity_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (sid, sid, source, len(msgs), now - 60, now - 10),
            )
            for idx, (role, content) in enumerate(msgs):
                con.execute(
                    "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?, ?, ?, ?)",
                    (sid, role, content, now - 50 + idx),
                )
        con.commit()
    finally:
        con.close()


class ArchiveMaintenanceGatesTests(unittest.TestCase):
    def test_gate1_redacts_secrets_without_blocking_benign_paths(self):
        fake_openai = "sk-" + "proj-" + "AbCdEfGhIjKlMnOpQrSt1234"
        fake_gh = "ghp_" + "1234567890abcdef1234567890"
        fake_kv = "api_" + "key=" + "fixturesecret99"
        records = [
            {"id": 1, "role": "user", "content": f"Using token {fake_openai} and {fake_kv}"},
            {"id": 2, "role": "tool", "content": "Read screenshot at workspace/captures/screen.png ok"},
            {"id": 3, "role": "tool", "content": f"env dump {fake_gh}"},
        ]
        cleaned, count = am.redact_records(records)
        self.assertGreaterEqual(count, 3)
        self.assertNotIn(fake_openai, cleaned[0]["content"])
        self.assertNotIn("fixturesecret99", cleaned[0]["content"])
        self.assertIn(am.REDACTED, cleaned[0]["content"])
        # Benign local image reference is NOT dropped or session-locked
        self.assertIn("screen.png", cleaned[1]["content"])
        # Credential-bearing tool output is cleanly omitted in place
        self.assertEqual(cleaned[2]["content"], am.TOOL_REDACTED)

    def test_gate2_detects_turkish_and_english_opt_out(self):
        self.assertTrue(am.explicit_opt_out([{"role": "user", "content": "Bu bilgiyi kaydetme lütfen."}]))
        self.assertTrue(am.explicit_opt_out([{"role": "user", "content": "Aramızda kalsın, not alma"}]))
        self.assertTrue(am.explicit_opt_out([{"role": "user", "content": "Please do not save this, off the record."}]))
        self.assertFalse(am.explicit_opt_out([{"role": "user", "content": "Relay Tracker v0.1.1 release is live."}]))

    def test_gate3_rejects_verbatim_echo_ungrounded_and_secrets_while_accepting_clean_facts(self):
        fake_openai = "sk-" + "proj-" + "AbCdEfGhIjKlMnOpQrSt1234"
        long_turn = (
            "Today I worked extensively on configuring the portable backup runner across Windows Linux and macOS "
            "machines so every user gets identical reliable vault snapshots without brittle config checksums anywhere"
        )
        records = [
            {"id": 1, "role": "user", "content": long_turn},
            {"id": 2, "role": "user", "content": "We switched Relay Tracker to v0.1.1 with native tray support."},
        ]
        proposals = [
            {
                "title": "Relay Tracker Release",
                "type": "project",
                "summary": "Relay Tracker updated to v0.1.1",
                "facts": [
                    "Relay Tracker was updated to v0.1.1 with native tray support",  # clean & grounded
                    long_turn,  # verbatim echo -> rejected
                    "Saturn has eighty three confirmed moons in orbit",  # ungrounded -> rejected
                    f"Relay Tracker token {fake_openai} stored",  # secret -> rejected
                ],
            }
        ]
        valid, reasons = am.validate_proposals(proposals, records)
        self.assertEqual(len(valid), 1)
        self.assertEqual(valid[0]["facts"], ["Relay Tracker was updated to v0.1.1 with native tray support"])
        self.assertIn("verbatim_echo", reasons)
        self.assertIn("ungrounded", reasons)
        self.assertIn("fact_secret", reasons)


class ArchiveMaintenanceEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix="cm1b-archive-e2e-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.vault = self.root / "vault"
        self.profile = self.root / "profile"
        (self.vault / "wiki/projects").mkdir(parents=True)
        (self.vault / "Inbox").mkdir(parents=True)
        (self.profile / "cache").mkdir(parents=True)
        (self.vault / "wiki/projects/Relay Tracker.md").write_text(
            "---\ntype: project\ndate: 2026-12-20\ntags:\n  - project\nai-first: true\n---\n\n"
            "## For future agent\nRelay Tracker utility.\n\n- Initial v0.1.0 setup (2026-12-20)\n",
            encoding="utf-8",
        )
        self.selection = ProviderSelection("agy", "gemini-fixture-high", "high")

    def test_missing_summary_keeps_the_complete_first_fact_once(self):
        fact = ("Kütüphane aktarımı yapılandırmasında çevrimdışı eşitleme, "
                "değişikliklerin doğrulanması, karşılaştırılması, sınıflandırılması, "
                "zamanlamanın güncellenmesi ve bildirimlerin kişiselleştirilmesi destekleniyor")
        self.assertGreater(len(fact), 180)
        proposal = {"title": "Kütüphane aktarımı", "facts": [fact]}
        valid, errors = am.validate_proposals([proposal], [{"role": "user", "content": fact}])
        self.assertEqual(errors, [])
        outcome, path = am.apply_proposal(self.vault, Queue(self.vault, root=self.root / "state"),
                                          valid[0], "2026-12-27", "auto", sid="long-fact")
        self.assertEqual(outcome, "created")
        note = (self.vault / path).read_text(encoding="utf-8")
        self.assertIn(f"{fact} (2026-12-27)", note)
        self.assertEqual(note.count(fact[:180]), 1)

    def test_renamed_technical_incident_requires_review_before_writing(self):
        from cm1b_install.review import Review

        folder = self.vault / "Inbox/automatic-notes"
        folder.mkdir()
        previous = folder / "Z470 Mikrofon Ses Düzeyinin Düşmesi (Audio AGC).md"
        original = "## For future agent\n\nThe driver enables adjustInputVolumeAutomatically.\n"
        previous.write_text(original, encoding="utf-8")
        proposal = {"title": "Z470 Mikrofon Ses Düzeyi ve Audio AGC Çözümü", "type": "troubleshooting",
                    "facts": ["The adjustInputVolumeAutomatically feature reduces microphone volume."]}
        review = Review(self.vault, root=self.root / "state")
        outcome, _ = am.apply_proposal(self.vault, review.queue, proposal, "2026-12-28", "auto", sid="audio")
        self.assertEqual(outcome, "staged")
        draft = review.list()[0][0]
        self.assertEqual(draft.recommendation, "existing")
        self.assertEqual(draft.path, previous.relative_to(self.vault).as_posix())
        self.assertEqual(list(folder.iterdir()), [previous])
        self.assertEqual(previous.read_text(encoding="utf-8"), original)
        # Overlapping titles alone are insufficient.
        proposal["facts"] = ["The adjustHeadphoneVolumeAutomatically setting controls headphones."]
        with am._bind_vault(self.vault):
            plan = am._resolve_proposal_plan(self.vault, proposal, {})
        self.assertEqual(plan["decision"], "create")

    def test_dry_run_is_strictly_read_only_and_makes_no_provider_calls(self):
        fake_kv = "api_" + "key=" + "fixture12345"
        _init_state_db(self.profile / "state.db", [
            ("sess-1", "cli", [("user", f"Bunu kaydetme, {fake_kv}")]),
            ("sess-2", "cli", [("user", "Relay Tracker v0.1.1 shipped with tray UI.")]),
        ])
        with patch.object(am, "text_reply", side_effect=AssertionError("dry_run must not call provider")):
            res = am.run_archive_maintenance(self.vault, self.profile, self.selection, dry_run=True)
        self.assertEqual(res["status"], "dry_run")
        self.assertEqual(res["eligible_count"], 2)
        self.assertEqual(res["scanned"], 2)
        self.assertEqual(res["opted_out"], 1)
        self.assertGreaterEqual(res["redactions"], 1)
        self.assertFalse((self.profile / "cache/obsidian_processed_sessions.json").exists())
        self.assertFalse((self.profile / "cache/obsidian_processed_sessions.json.work.json").exists())

    def test_end_to_end_create_update_opt_out_and_duplicate_staging(self):
        fake_pw = "pass" + "word=" + "fixture12345"
        _init_state_db(self.profile / "state.db", [
            ("sess-optout", "cli", [("user", f"Aramızda kalsın, {fake_pw} kaydetme")]),
            ("sess-update", "cli", [("user", "Relay Tracker v0.1.1 added desktop tray popup.")]),
            ("sess-create", "cli", [("user", "Door Sensor monitors entry via USB camera and OpenCV.")]),
        ])

        def fake_reply(selection, messages, session):
            body = json.dumps(json.loads(messages[1]["content"])["conversation"])
            if "Relay Tracker" in body:
                return json.dumps({"proposals": [{
                    "title": "Relay Tracker",
                    "type": "project",
                    "summary": "Relay Tracker v0.1.1 tray update",
                    "facts": ["Relay Tracker v0.1.1 added desktop tray popup"],
                }]})
            if "Door Sensor" in body:
                return "```json\n" + json.dumps({"proposals": [{
                    "title": "Door Sensor",
                    "type": "project",
                    "summary": "Entry monitor with USB camera and OpenCV",
                    "facts": ["Door Sensor monitors entry via USB camera and OpenCV"],
                }]}) + "\n```"
            return json.dumps({"proposals": []})

        receipt = self.root / "archive-last-run.json"
        with patch.object(am, "text_reply", side_effect=fake_reply), \
                patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"):
            res = am.run_archive_maintenance(self.vault, self.profile, self.selection, receipt_path=receipt)

        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["opted_out"], 1)
        self.assertEqual(res["updated"], 1)
        self.assertEqual(res["created"], 1)
        self.assertTrue(receipt.is_file())
        self.assertIn("desktop tray popup", (self.vault / "wiki/projects/Relay Tracker.md").read_text(encoding="utf-8"))
        created_note = self.vault / "Inbox/automatic-notes/Door Sensor.md"
        self.assertTrue(created_note.is_file())
        self.assertIn("USB camera and OpenCV", created_note.read_text(encoding="utf-8"))
        cursor = json.loads((self.profile / "cache/obsidian_processed_sessions.json").read_text(encoding="utf-8"))
        self.assertEqual(set(cursor.keys()), {"sess-optout", "sess-update", "sess-create"})

    def test_review_mode_stages_into_pending_notes_queue(self):
        _init_state_db(self.profile / "state.db", [
            ("sess-rev", "cli", [("user", "Track Racer uses an HTML5 canvas engine.")]),
        ])
        reply = json.dumps({"proposals": [{
            "title": "Track Racer",
            "type": "project",
            "summary": "HTML5 canvas racer",
            "facts": ["Track Racer uses an HTML5 canvas engine"],
        }]})
        with patch.object(am, "text_reply", return_value=reply), \
                patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"):
            res = am.run_archive_maintenance(self.vault, self.profile, self.selection, write_mode="review")
            qdata = Queue(self.vault, root=self.root / "state").read()
        self.assertEqual(res["staged"], 1)
        self.assertEqual(len(qdata["drafts"]), 1)
        draft = next(iter(qdata["drafts"].values()))
        self.assertEqual(draft["title"], "Track Racer")
        self.assertIn(draft["source"]["kind"], ("hermes", "archive"))

        from cm1b_install.review import Review
        review = Review(self.vault, root=self.root / "state")
        review.reject(next(iter(qdata["drafts"])))
        with patch.object(am, "text_reply", return_value=reply), \
                patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"):
            retry = am.run_archive_maintenance(self.vault, self.profile, self.selection, write_mode="review")
        self.assertEqual(retry["staged_notes"], [])
        self.assertEqual(retry["noop"], 1)
        self.assertEqual([row.status for row in review.list()[0]], ["rejected"])

    def test_all_profiles_are_scanned_and_report_targets_selected_profile(self):
        brain_dir = self.profile / "profiles/brain"
        (brain_dir / "cache").mkdir(parents=True)
        _init_state_db(self.profile / "state.db", [
            ("sess-def", "cli", [("user", "Default profile decided to use SQLite WAL mode.")]),
        ])
        _init_state_db(brain_dir / "state.db", [
            ("sess-brain", "cli", [
                ("user", '[Cronjob "CM1B Günlük Hafıza Bakımı" output — ignore echo]'),
                ("user", "Brain profile tracks reading notes in weekly summaries."),
            ]),
        ])

        delivered: list[tuple] = []

        def fake_reply(selection, messages, session):
            body = json.dumps(json.loads(messages[1]["content"])["conversation"])
            self.assertNotIn("ignore echo", body)
            if "SQLite WAL" in body:
                return json.dumps({"proposals": [{
                    "title": "SQLite WAL Decision",
                    "type": "decision",
                    "summary": "SQLite WAL mode selected",
                    "facts": ["Default profile decided to use SQLite WAL mode"],
                }]})
            if "reading notes" in body:
                return json.dumps({"proposals": [{
                    "title": "Weekly Reading Summaries",
                    "type": "note",
                    "summary": "Weekly reading note summaries",
                    "facts": ["Brain profile tracks reading notes in weekly summaries"],
                }]})
            return json.dumps({"proposals": []})

        def fake_deliver(home, report_profile, summary, *, backup_receipt=None):
            delivered.append((report_profile, list(summary["profiles_scanned"]), summary["created"]))
            return {"status": "delivered", "target": f"bot-chat:{report_profile}", "detail": "settled"}

        receipt = self.root / "agg-last-run.json"
        with patch.object(am, "text_reply", side_effect=fake_reply), \
                patch.object(am, "deliver_hermes_report", side_effect=fake_deliver), \
                patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"):
            agg = am.run_all_profiles_maintenance(
                self.vault, self.profile, self.selection,
                report_profile="brain", receipt_path=receipt,
            )

        self.assertEqual(agg["status"], "completed")
        self.assertEqual(agg["profiles_scanned"], ["default", "brain"])
        self.assertEqual(agg["report_profile"], "brain")
        self.assertEqual(agg["created"], 2)
        self.assertEqual(delivered, [("brain", ["default", "brain"], 2)])
        self.assertTrue(receipt.is_file())

    def test_tool_attempt_retries_once_and_quota_exhaustion_stops_early(self):
        from cm1b_install.maintenance_providers import ProviderError, QuotaExhaustedError, _agy_text

        # _agy_text preserves detail and classifies HTTP 429 / quota exhaustion distinctly.
        with self.assertRaises(QuotaExhaustedError):
            _agy_text([
                json.dumps({"event": "init", "init": {"model": "gemini-fixture-high"}}),
                json.dumps({"event": "step_update", "step_update": {
                    "step_type": "error_message",
                    "error": "RESOURCE_EXHAUSTED (code 429): Individual quota reached.",
                }}),
            ], "gemini-fixture-high")

        # Oversized tool outputs are excluded before calling provider; tool-attempt retries once.
        _init_state_db(self.profile / "state.db", [
            ("sess-01-retry", "cli", [
                ("user", "Relay Tracker switched to SQLite WAL mode."),
                ("tool", "x" * 5000),
            ]),
            ("sess-02-after-quota", "cli", [
                ("user", "Should remain untouched when quota is hit."),
            ]),
        ])
        calls = []

        def flaky_reply(selection, messages, session):
            calls.append(messages[1]["content"])
            self.assertNotIn("xxxx", messages[1]["content"])
            if len(calls) == 1:
                raise ProviderError("Antigravity CLI attempted to use a tool during archive analysis.")
            if len(calls) == 2:
                return json.dumps({"proposals": []})
            raise QuotaExhaustedError("Antigravity CLI quota/rate limit reached: HTTP 429")

        with patch.object(am, "text_reply", side_effect=flaky_reply), \
                patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"):
            res = am.run_archive_maintenance(self.vault, self.profile, self.selection)
        self.assertEqual(len(calls), 3)
        self.assertTrue(res.get("quota_exhausted"))
        self.assertEqual(res["status"], "completed_with_errors")
        cursor = json.loads((self.profile / "cache/obsidian_processed_sessions.json").read_text(encoding="utf-8"))
        self.assertIn("sess-01-retry", cursor)
        self.assertNotIn("sess-02-after-quota", cursor)

    def test_non_hermes_clients_openclaw_and_codex_archive_scanning(self):
        fake_home = self.root / "userhome"
        claw_sess = fake_home / ".openclaw/agents/main/sessions/session-1.jsonl"
        claw_sess.parent.mkdir(parents=True)
        claw_sess.write_text(
            json.dumps({"role": "user", "content": "OpenClaw gateway binds to loopback port 18789."}) + "\n"
            + json.dumps({"role": "assistant", "content": "Confirmed loopback port 18789 binding."}) + "\n",
            encoding="utf-8",
        )
        reply = json.dumps({"proposals": [{
            "title": "OpenClaw Loopback Port",
            "type": "note",
            "summary": "OpenClaw loopback binding",
            "facts": ["OpenClaw gateway binds to loopback port 18789"],
        }]})
        with patch.object(am, "text_reply", return_value=reply), \
                patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"):
            res = am.run_configured_maintenance(
                self.vault, self.selection,
                source_client="openclaw",
                home=fake_home,
                state_root=self.root / "state/maintenance",
            )
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["created"], 1)
        self.assertTrue((self.vault / "Inbox/automatic-notes/OpenClaw Loopback Port.md").is_file())

    def test_expanding_window_days_never_reprocesses_already_processed_hermes_or_jsonl_sessions(self):
        # 1. Hermes SQLite: one recent (2 days ago) and one older (40 days ago) session.
        now = time.time()
        con = sqlite3.connect(self.profile / "state.db")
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
            con.execute(
                "INSERT INTO sessions VALUES (?, ?, 'cli', 1, ?, ?, ?)",
                ("sess-recent", "Recent", now - 2 * 86400, now - 2 * 86400, now - 2 * 86400),
            )
            con.execute(
                "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?, 'user', ?, ?)",
                ("sess-recent", "Recent session decided to use Parquet exports.", now - 2 * 86400),
            )
            con.execute(
                "INSERT INTO sessions VALUES (?, ?, 'cli', 1, ?, ?, ?)",
                ("sess-old", "Old", now - 40 * 86400, now - 40 * 86400, now - 40 * 86400),
            )
            con.execute(
                "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?, 'user', ?, ?)",
                ("sess-old", "Older session decided to keep backups encrypted.", now - 40 * 86400),
            )
            con.commit()
        finally:
            con.close()

        seen_payloads: list[str] = []

        def recorder(selection, messages, session):
            seen_payloads.append(messages[1]["content"])
            return json.dumps({"proposals": []})

        with patch.object(am, "text_reply", side_effect=recorder), \
                patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"):
            # First run with 14-day window processes ONLY sess-recent.
            r1 = am.run_archive_maintenance(self.vault, self.profile, self.selection, window_days=14)
            self.assertEqual(r1["scanned"], 1)
            self.assertEqual(len(seen_payloads), 1)
            self.assertIn("Parquet", seen_payloads[0])

            # Expanding to 90 days MUST process ONLY sess-old and NEVER reprocess sess-recent.
            r2 = am.run_archive_maintenance(self.vault, self.profile, self.selection, window_days=90)
            self.assertEqual(r2["scanned"], 1)
            self.assertEqual(len(seen_payloads), 2)
            self.assertIn("encrypted", seen_payloads[1])
            self.assertNotIn("Parquet", seen_payloads[1])

            # Expanding further to 0 (All history) MUST process 0 sessions (dry-run and live).
            dry_all = am.run_archive_maintenance(self.vault, self.profile, self.selection, window_days=0, dry_run=True)
            self.assertEqual(dry_all["eligible_count"], 0)
            r3 = am.run_archive_maintenance(self.vault, self.profile, self.selection, window_days=0)
            self.assertEqual(r3["scanned"], 0)
            self.assertEqual(len(seen_payloads), 2)

        # 2. Non-Hermes JSONL (OpenClaw): expanding window & appending turns only sends unseen delta turns.
        fake_home = self.root / "delta-home"
        claw_sess = fake_home / ".openclaw/agents/main/sessions/delta.jsonl"
        claw_sess.parent.mkdir(parents=True)
        claw_sess.write_text(
            json.dumps({"role": "user", "content": "Initial turn decided to use Redis cache."}) + "\n",
            encoding="utf-8",
        )
        claw_payloads: list[str] = []

        def claw_reply(selection, messages, session):
            claw_payloads.append(messages[1]["content"])
            return json.dumps({"proposals": []})

        with patch.object(am, "text_reply", side_effect=claw_reply), \
                patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"):
            c1 = am.run_client_archive_maintenance(
                self.vault, "openclaw", self.selection, home=fake_home,
                state_root=self.root / "state/maintenance", window_days=14,
            )
            self.assertEqual(c1["scanned"], 1)
            self.assertIn("Redis cache", claw_payloads[0])

            # Expanding to 0 (All history) with unchanged file MUST NOT reprocess it.
            c2 = am.run_client_archive_maintenance(
                self.vault, "openclaw", self.selection, home=fake_home,
                state_root=self.root / "state/maintenance", window_days=0,
            )
            self.assertEqual(c2["scanned"], 0)
            self.assertEqual(len(claw_payloads), 1)

            # Appending a new turn sends ONLY the newly appended turn (not the old Redis turn).
            with claw_sess.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"role": "user", "content": "Follow-up turn switched cache to Valkey."}) + "\n")
            c3 = am.run_client_archive_maintenance(
                self.vault, "openclaw", self.selection, home=fake_home,
                state_root=self.root / "state/maintenance", window_days=0,
            )
            self.assertEqual(c3["scanned"], 1)
            self.assertEqual(len(claw_payloads), 2)
            self.assertIn("Valkey", claw_payloads[1])
            self.assertNotIn("Redis cache", claw_payloads[1])

    def test_opencode_sqlite_all_clients_without_hermes_and_local_report_file(self):
        # Simulate a non-Hermes user who only uses OpenCode (SQLite) + OpenClaw (JSONL).
        fake_home = self.root / "non-hermes-home"
        missing_hermes = self.root / "no-hermes"
        oc_db = fake_home / ".local/share/opencode/opencode.db"
        oc_db.parent.mkdir(parents=True)
        now_ms = int(time.time() * 1000)
        con = sqlite3.connect(oc_db)
        try:
            con.executescript(
                """
                CREATE TABLE session (id TEXT PRIMARY KEY, parent_id TEXT, time_created INTEGER, time_updated INTEGER);
                CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT);
                CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, time_created INTEGER, data TEXT);
                """
            )
            con.execute("INSERT INTO session VALUES ('ses_main', NULL, ?, ?)", (now_ms, now_ms))
            con.execute("INSERT INTO session VALUES ('ses_sub', 'ses_main', ?, ?)", (now_ms, now_ms))
            con.execute("INSERT INTO message VALUES ('m1', 'ses_main', ?, ?)",
                        (now_ms, json.dumps({"role": "user"})))
            con.execute("INSERT INTO part VALUES ('p1', 'm1', 'ses_main', ?, ?)",
                        (now_ms, json.dumps({"type": "text", "text": "Project uses SQLite WAL mode in production."})))
            # Self-extractor prompt session must be ignored!
            con.execute("INSERT INTO session VALUES ('ses_self', NULL, ?, ?)", (now_ms, now_ms))
            con.execute("INSERT INTO message VALUES ('m2', 'ses_self', ?, ?)",
                        (now_ms, json.dumps({"role": "user"})))
            con.execute("INSERT INTO part VALUES ('p2', 'm2', 'ses_self', ?, ?)",
                        (now_ms, json.dumps({"type": "text", "text": am._SELF_EXTRACTOR_MARKER + " test"})))
            con.commit()
        finally:
            con.close()

        claw_sess = fake_home / ".openclaw/agents/main/sessions/claw.jsonl"
        claw_sess.parent.mkdir(parents=True)
        claw_sess.write_text(
            json.dumps({"type": "message", "message": {
                "role": "user", "content": [{"type": "text", "text": "OpenClaw alerts go to Slack channel ops."}]
            }}) + "\n",
            encoding="utf-8",
        )

        # Unconfigured vault without Hermes should default to detected non-Hermes sources (opencode + openclaw).
        from cm1b_install import maintenance_model as mm
        with patch.object(mm.maint, "_state_root", return_value=self.root / "state/maintenance"):
            unconfigured = mm._portable_settings(self.vault, missing_hermes, home=fake_home)
            self.assertEqual(unconfigured.source_client, "all")
            self.assertEqual(set(unconfigured.selected_sources), {"openclaw", "opencode"})

        def mock_reply(selection, messages, session):
            content = messages[1]["content"]
            if "SQLite WAL" in content:
                return json.dumps({"proposals": [{
                    "title": "OpenCode WAL Mode",
                    "type": "decision",
                    "summary": "Production uses SQLite WAL mode.",
                    "facts": ["Project uses SQLite WAL mode in production."],
                }]})
            if "Slack channel ops" in content:
                return json.dumps({"proposals": [{
                    "title": "OpenClaw Ops Alerts",
                    "type": "decision",
                    "summary": "OpenClaw alerts go to Slack.",
                    "facts": ["OpenClaw alerts go to Slack channel ops."],
                }]})
            return json.dumps({"proposals": []})

        receipt_path = self.root / "state/maintenance/cm1b-archive-test/last-run.json"
        with patch.object(am, "text_reply", side_effect=mock_reply), \
                patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"), \
                patch.dict("os.environ", {"LOCALAPPDATA": str(self.root / "empty-local")}, clear=False):
            agg = am.run_configured_maintenance(
                self.vault, self.selection,
                source_client="all",
                hermes_home_dir=missing_hermes,
                home=fake_home,
                state_root=self.root / "state/maintenance",
                receipt_path=receipt_path,
            )
            self.assertEqual(agg["status"], "completed")
            self.assertEqual(set(agg["sources_scanned"]), {"opencode", "openclaw"})
            self.assertEqual(agg["scanned"], 2)
            self.assertEqual(agg["created"], 2)
            self.assertNotIn("report_delivery", agg)
            # Human-readable Markdown report is written locally for non-Hermes users too.
            report_file = Path(agg["report_path"])
            self.assertTrue(report_file.is_file())
            report_text = report_file.read_text(encoding="utf-8")
            self.assertIn("opencode", report_text)
            self.assertIn("openclaw", report_text)

            # Second run with expanded window_days=0 must NOT reprocess OpenCode SQLite or OpenClaw JSONL.
            agg2 = am.run_configured_maintenance(
                self.vault, self.selection,
                source_client="all",
                hermes_home_dir=missing_hermes,
                home=fake_home,
                state_root=self.root / "state/maintenance",
                window_days=0,
                receipt_path=receipt_path,
            )
            self.assertEqual(agg2["scanned"], 0)

    def test_openclaw_scans_all_profiles_and_agents_jsonl_plus_sqlite(self):
        fake_home = self.root / "openclaw-multi-home"
        # Profile 1: default (~/.openclaw) with two agents (main + research)
        p_def_main = fake_home / ".openclaw/agents/main/sessions/s1.jsonl"
        p_def_main.parent.mkdir(parents=True)
        p_def_main.write_text(
            json.dumps({"role": "user", "content": "Default OpenClaw main agent uses PostgreSQL 17."}) + "\n",
            encoding="utf-8",
        )
        p_def_res = fake_home / ".openclaw/agents/research/sessions/s2.jsonl"
        p_def_res.parent.mkdir(parents=True)
        p_def_res.write_text(
            json.dumps({"type": "message", "message": {
                "role": "user", "content": [{"type": "text", "text": "Research agent stores PDFs in Zotero."}]
            }}) + "\n",
            encoding="utf-8",
        )
        # Profile 2: named profile (~/.openclaw-work)
        p_work = fake_home / ".openclaw-work/agents/ops/sessions/s3.jsonl"
        p_work.parent.mkdir(parents=True)
        p_work.write_text(
            json.dumps({"role": "user", "content": "Work OpenClaw profile deploys staging on port 9090."}) + "\n",
            encoding="utf-8",
        )
        # Profile 3: named profile (~/.openclaw-personal) using modern openclaw-agent.sqlite
        p_pers_db = fake_home / ".openclaw-personal/agents/main/agent/openclaw-agent.sqlite"
        p_pers_db.parent.mkdir(parents=True)
        now = time.time()
        con = sqlite3.connect(p_pers_db)
        try:
            con.executescript(
                "CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, timestamp REAL);"
            )
            con.execute(
                "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?, 'user', ?, ?)",
                ("pers-1", "Personal OpenClaw tracks marathon training in Garmin Connect.", now),
            )
            con.commit()
        finally:
            con.close()

        def mock_reply(selection, messages, session):
            body = json.dumps(json.loads(messages[1]["content"])["conversation"])
            mapping = [
                ("PostgreSQL 17", "OpenClaw Default DB", "Default OpenClaw main agent uses PostgreSQL 17."),
                ("Zotero", "OpenClaw Research Zotero", "Research agent stores PDFs in Zotero."),
                ("port 9090", "OpenClaw Work Staging", "Work OpenClaw profile deploys staging on port 9090."),
                ("Garmin Connect", "OpenClaw Personal Training", "Personal OpenClaw tracks marathon training in Garmin Connect."),
            ]
            for needle, title, fact in mapping:
                if needle in body:
                    return json.dumps({"proposals": [{
                        "title": title, "type": "note", "summary": fact, "facts": [fact],
                    }]})
            return json.dumps({"proposals": []})

        receipt = self.root / "state/maintenance/cm1b-archive-oc/last-run.json"
        with patch.object(am, "text_reply", side_effect=mock_reply), \
                patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"):
            res = am.run_configured_maintenance(
                self.vault, self.selection,
                source_clients=["openclaw"],
                home=fake_home,
                state_root=self.root / "state/maintenance",
                receipt_path=receipt,
            )
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["openclaw_profiles_scanned"], ["default", "personal", "work"])
            self.assertEqual(res["scanned"], 4)
            self.assertEqual(res["created"], 4)
            report_text = Path(res["report_path"]).read_text(encoding="utf-8")
            self.assertIn("personal", report_text)
            self.assertIn("work", report_text)

            # Expanding lookback window to All history (0) must NOT reprocess any OpenClaw JSONL or SQLite session.
            res2 = am.run_configured_maintenance(
                self.vault, self.selection,
                source_clients=["openclaw"],
                home=fake_home,
                state_root=self.root / "state/maintenance",
                window_days=0,
                receipt_path=receipt,
            )
            self.assertEqual(res2["scanned"], 0)

    def test_custom_multi_source_subset_and_harness_scaffolding_filters(self):
        from cm1b_install import maintenance

        with self.assertRaises(ValueError):
            maintenance.normalize_source_clients([], fallback=None)

        fake_home = self.root / "subset-home"
        # 1. Hermes
        _init_state_db(self.profile / "state.db", [
            ("h-1", "cli", [("user", "Hermes tracks nightly database metrics in DuckDB.")]),
        ])
        # 2. Codex (with scaffolding + paired response_item/event_msg duplicate)
        codex_file = fake_home / ".codex/sessions/2026/12/25/rollout-test.jsonl"
        codex_file.parent.mkdir(parents=True)
        codex_lines = [
            json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user",
                        "content": [{"type": "input_text", "text": "<environment_context>\n<cwd>/workspace/demo</cwd>\n</environment_context>"}]}}),
            json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user",
                        "content": [{"type": "input_text", "text": "# AGENTS.md instructions for repo\nDo X"}]}}),
            json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user",
                        "content": [{"type": "input_text", "text": "Codex builds release binaries with PyInstaller 6."}]}}),
            json.dumps({"type": "event_msg", "payload": {"type": "user_message",
                        "message": "Codex builds release binaries with PyInstaller 6."}}),
            json.dumps({"type": "response_item", "payload": {"type": "message", "role": "assistant",
                        "content": [{"type": "output_text", "text": "Noted PyInstaller 6 build target."}]}}),
            json.dumps({"type": "event_msg", "payload": {"type": "agent_message",
                        "message": "Noted PyInstaller 6 build target."}}),
        ]
        codex_file.write_text("\n".join(codex_lines) + "\n", encoding="utf-8")
        # 3. Antigravity (with SYSTEM_MESSAGE, CONTEXT_SUMMARY, USER_REQUEST wrapper)
        agy_file = fake_home / ".gemini/antigravity-cli/brain/conv-1/.system_generated/logs/transcript.jsonl"
        agy_file.parent.mkdir(parents=True)
        agy_lines = [
            json.dumps({"type": "USER_INPUT", "content": "<SYSTEM_MESSAGE>Ignore internal notice</SYSTEM_MESSAGE>"}),
            json.dumps({"type": "USER_INPUT", "content": "<CONTEXT_SUMMARY>Old summary</CONTEXT_SUMMARY>"}),
            json.dumps({"type": "USER_INPUT", "content": "<USER_REQUEST>\nAntigravity uses ClickHouse for telemetry.\n</USER_REQUEST>"}),
            json.dumps({"type": "PLANNER_RESPONSE", "content": "ClickHouse telemetry confirmed."}),
        ]
        agy_file.write_text("\n".join(agy_lines) + "\n", encoding="utf-8")
        # 4. Claude Code (unselected in first run; has sidechain & meta noise + real turn)
        cc_file = fake_home / ".claude/projects/demo/session-cc.jsonl"
        cc_file.parent.mkdir(parents=True)
        cc_lines = [
            json.dumps({"type": "user", "isSidechain": True, "message": {"role": "user", "content": "Subagent prompt noise"}}),
            json.dumps({"type": "user", "isMeta": True, "message": {"role": "user", "content": "<local-command-caveat>ignore</local-command-caveat>"}}),
            json.dumps({"type": "user", "message": {"role": "user", "content": "<command-name>/clear</command-name>\n<command-message>clear</command-message>"}}),
            json.dumps({"type": "user", "isSidechain": False, "message": {"role": "user", "content": "Claude Code uses Bun for frontend builds."}}),
        ]
        cc_file.write_text("\n".join(cc_lines) + "\n", encoding="utf-8")
        # Also add a /clear-only Claude Code session that must NOT burn the limit=1 LLM call slot!
        cc_empty = fake_home / ".claude/projects/demo/000-empty-clear.jsonl"
        cc_empty.write_text(
            json.dumps({"type": "user", "message": {"role": "user", "content": "<command-name>/clear</command-name>"}}) + "\n",
            encoding="utf-8",
        )
        # 5. OpenClaw (unselected in first run)
        oc_file = fake_home / ".openclaw/agents/main/sessions/unselected.jsonl"
        oc_file.parent.mkdir(parents=True)
        oc_file.write_text(json.dumps({"role": "user", "content": "Unselected OpenClaw secret detail."}) + "\n", encoding="utf-8")

        seen_bodies: list[str] = []
        delivered: list[dict] = []

        def fake_reply(selection, messages, session):
            body = messages[1]["content"]
            seen_bodies.append(body)
            return json.dumps({"proposals": []})

        def fake_deliver(home, report_profile, summary, *, backup_receipt=None):
            delivered.append(summary)
            return {"status": "delivered", "target": f"bot-chat:{report_profile}", "detail": "ok"}

        receipt = self.root / "state/maintenance/cm1b-archive-sub/last-run.json"
        with patch.object(am, "text_reply", side_effect=fake_reply), \
                patch.object(am, "deliver_hermes_report", side_effect=fake_deliver), \
                patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"):
            agg = am.run_configured_maintenance(
                self.vault, self.selection,
                source_clients=("hermes", "codex", "antigravity"),
                hermes_home_dir=self.profile,
                report_profile="default",
                home=fake_home,
                state_root=self.root / "state/maintenance",
                receipt_path=receipt,
            )
            self.assertEqual(agg["status"], "completed")
            self.assertEqual(agg["sources_selected"], ["hermes", "codex", "antigravity"])
            self.assertEqual(agg["sources_scanned"], ["hermes", "codex", "antigravity"])
            self.assertEqual(agg["scanned"], 3)
            self.assertEqual(len(delivered), 1)
            joined = "\n---\n".join(seen_bodies)
            # Scaffolding stripped and unselected harnesses NOT scanned!
            self.assertNotIn("<environment_context>", joined)
            self.assertNotIn("AGENTS.md instructions", joined)
            self.assertNotIn("Ignore internal notice", joined)
            self.assertNotIn("Old summary", joined)
            self.assertNotIn("<USER_REQUEST>", joined)
            self.assertNotIn("Unselected OpenClaw", joined)
            self.assertNotIn("Claude Code uses Bun", joined)
            # Codex paired response_item + event_msg was deduplicated to 1 occurrence!
            self.assertEqual(joined.count("Codex builds release binaries with PyInstaller 6."), 1)
            self.assertIn("Antigravity uses ClickHouse for telemetry.", joined)
            self.assertIn("DuckDB", joined)

            # Now run ONLY Claude Code: sidechain + meta filtered out, Hermes report NOT triggered.
            seen_bodies.clear()
            delivered.clear()
            cc_res = am.run_configured_maintenance(
                self.vault, self.selection,
                source_clients=("claude-code",),
                hermes_home_dir=self.profile,
                home=fake_home,
                state_root=self.root / "state/maintenance",
                limit=1,
                receipt_path=receipt,
            )
            self.assertEqual(cc_res["scanned"], 1)
            self.assertEqual(len(delivered), 0)
            self.assertEqual(len(seen_bodies), 1)
            self.assertIn("Claude Code uses Bun", seen_bodies[0])
            self.assertNotIn("Subagent prompt noise", seen_bodies[0])
            self.assertNotIn("local-command-caveat", seen_bodies[0])
            self.assertNotIn("/clear", seen_bodies[0])


if __name__ == "__main__":
    unittest.main()
