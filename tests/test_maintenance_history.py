"""Verify persistent maintenance history across archive, local backup, and Drive backup runs."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time
import unittest
from unittest.mock import patch

from cm1b_install import archive_maintenance as am
from cm1b_install import maintenance_history as mh
from cm1b_install.maintenance_providers import ProviderSelection
from payload.mcp import vault_ops as V
from payload.scripts import vault_backup
from tests.filesystem import TemporaryDirectory


class MaintenanceHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix="cm1b-history-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.vault = self.root / "vault"
        (self.vault / "wiki/projects").mkdir(parents=True)
        (self.vault / "Inbox").mkdir(parents=True)
        self.state_root = self.root / "state/maintenance"

    def test_records_filters_deduplicates_legacy_and_formats_tr_en_details(self):
        t1 = "2026-12-25T10:00:00+00:00"
        t2 = "2026-12-25T10:00:15+00:00"
        t3 = "2026-12-25T11:00:00+00:00"
        t4 = "2026-12-25T12:00:00+00:00"

        # 1. Seed a legacy archive receipt on disk (should backfill automatically).
        key = vault_backup.vault_id(self.vault)[:24]
        legacy_dir = self.state_root / f"cm1b-archive-{key}"
        legacy_dir.mkdir(parents=True)
        (legacy_dir / "last-run.json").write_text(
            json.dumps({
                "started_at": t1,
                "finished_at": t2,
                "status": "completed_with_errors",
                "provider": "agy",
                "model": "gemini-helium-high",
                "effort": "high",
                "sources_scanned": ["hermes"],
                "profiles_scanned": ["default", "brain"],
                "eligible_count": 3,
                "scanned": 2,
                "created": 1,
                "updated": 1,
                "staged": 0,
                "noop": 0,
                "opted_out": 0,
                "redactions": 2,
                "quota_exhausted": True,
                "created_notes": ["Inbox/automatic-notes/New Spec.md"],
                "updated_notes": ["wiki/projects/CM1B.md"],
                "errors": [{"profile": "brain", "session": "s-9", "error": "HTTP 429 quota reached"}],
            }),
            encoding="utf-8",
        )

        # 2. Record a manual Drive backup and a scheduled local backup via record_run.
        mh.record_run(
            self.vault, "local_backup",
            {"started_at": t3, "finished_at": t3, "status": "verified", "archive": "vault-2026-12-25.zip", "bytes": 2_097_152},
            trigger="scheduled", state_root=self.state_root,
        )
        mh.record_run(
            self.vault, "drive_backup",
            {"started_at": t4, "finished_at": t4, "status": "failed", "error": "VerificationError", "detail": "Token expired"},
            trigger="manual", state_root=self.state_root,
        )

        all_rows = mh.read_history(self.vault, state_root=self.state_root)
        self.assertEqual([r["kind"] for r in all_rows], ["drive_backup", "local_backup", "archive"])
        self.assertEqual(all_rows[0]["trigger"], "manual")
        self.assertEqual(all_rows[1]["trigger"], "scheduled")

        # Filter by kind works cleanly.
        archive_only = mh.read_history(self.vault, state_root=self.state_root, kind="archive")
        self.assertEqual(len(archive_only), 1)
        arch = archive_only[0]
        self.assertEqual(arch["duration_seconds"], 15.0)
        self.assertEqual(arch["created_notes"], ["Inbox/automatic-notes/New Spec.md"])
        self.assertEqual(arch["updated_notes"], ["wiki/projects/CM1B.md"])

        # Turkish and English detailed explanations show changed notes, unchanged counts, and error causes.
        tr_text = "".join(seg for seg, _ in mh.detail_segments(arch, "tr"))
        en_text = "".join(seg for seg, _ in mh.detail_segments(arch, "en"))
        self.assertIn("NELER DEĞİŞTİ", tr_text)
        self.assertIn("Inbox/automatic-notes/New Spec.md", tr_text)
        self.assertIn("wiki/projects/CM1B.md", tr_text)
        self.assertIn("HTTP 429", tr_text)
        self.assertIn("WHAT CHANGED", en_text)
        self.assertIn("ERRORS & CAUSES", en_text)

        err_text = "".join(seg for seg, _ in mh.detail_segments(all_rows[0], "tr"))
        self.assertIn("Token expired", err_text)

    def test_files_are_bound_to_the_run_not_the_shared_report(self):
        legacy = self.state_root / f"cm1b-archive-{vault_backup.vault_id(self.vault)[:24]}"
        legacy.mkdir(parents=True)
        shared = legacy / "last-report.md"
        shared.write_text("UNRELATED_REPORT_CONTENT", encoding="utf-8")
        for i in (1, 2):
            raw = dict(started_at=f"2026-05-0{i}T11:00:00Z", finished_at=f"2026-05-0{i}T11:01:00Z",
                       status="completed", report_path=str(shared), source_client="all",
                       created=1, created_notes=[f"Inbox/Fresh {i}.md"],
                       updated=1, updated_notes=[f"wiki/projects/Plan {i}.md"],
                       staged=1, staged_notes=[f"Draft {i}"])
            mh.record_run(self.vault, "archive", raw, state_root=self.state_root)
        raw["runs"] = [dict(source_client="hermes", updated_notes=raw["updated_notes"], profile="PRIVATE_PROFILE"),
                       dict(source_client="codex", created_notes=raw["created_notes"], chats=["PRIVATE_TEXT"])]
        (legacy / "last-run.json").write_text(json.dumps(raw), encoding="utf-8")
        latest, previous = mh.read_history(self.vault, state_root=self.state_root)
        for lang in ("tr", "en"):
            def display(item):
                return "".join(s for s, _ in mh.detail_segments(item, lang, files_only=True))
            old, new = display(previous), display(latest)
            self.assertIn("wiki/projects/Plan 1.md", old)
            self.assertNotIn("Plan 2", old)
            self.assertNotIn("Codex", old)
            for piece in ("Draft 2", "Codex", "Inbox/Fresh 2.md", "Hermes", "wiki/projects/Plan 2.md"):
                self.assertIn(piece, new)
            self.assertNotIn("Draft 1", new)
            self.assertNotIn("UNRELATED_REPORT_CONTENT", old + new)
        entry = mh.record_run(self.vault, "archive", raw, state_root=self.state_root)
        self.assertEqual(entry["file_sources"], latest["file_sources"])
        self.assertNotIn("PRIVATE_", json.dumps(entry))

    def test_missing_file_details_and_previews_are_explicit(self):
        partial = dict(kind="archive", updated=5, updated_notes=["one.md"], dry_run=True)
        text = "".join(s for s, _ in mh.file_segments(partial))
        self.assertIn("Preview", text)
        self.assertIn("4 entries", text)
        self.assertIn("one.md", text)
        self.assertIn("kaydedilmedi", mh.file_segments({}, "tr")[0][0])

    def test_only_a_known_client_can_label_a_profile_run(self):
        paths = ["wiki/Plan.md"]
        raw = dict(source_client="hermes", runs=[dict(updated_notes=paths)], updated_notes=paths)
        entry = mh.normalize_entry("archive", raw)
        self.assertEqual(entry["file_sources"], {paths[0]: ["hermes"]})
        self.assertNotIn("file_sources", mh.normalize_entry("archive", dict(raw, source_client="all")))
        for extra in ([], {paths[0]: None}, {paths[0]: [{}]}):
            text = "".join(s for s, _ in mh.file_segments(dict(entry, file_sources=extra)))
            self.assertIn(paths[0], text)
            self.assertNotIn("Hermes", text)

    def test_archive_run_records_exact_changed_notes_and_kaydetme_opt_out(self):
        self.assertTrue(am.explicit_opt_out([{"role": "user", "content": "[kaydetme] Özel not"}]))

        fake_home = self.root / "home"
        claw = fake_home / ".openclaw/agents/main/sessions/s1.jsonl"
        claw.parent.mkdir(parents=True)
        claw.write_text(
            json.dumps({"role": "user", "content": "Deployment cluster runs Kubernetes 1.32 on Hetzner."}) + "\n",
            encoding="utf-8",
        )
        sel = ProviderSelection("agy", "gemini-fixture-high", "high")
        reply = json.dumps({"proposals": [{
            "title": "Cluster Platform",
            "type": "project",
            "summary": "Kubernetes 1.32 on Hetzner",
            "facts": ["Deployment cluster runs Kubernetes 1.32 on Hetzner"],
        }]})
        with patch.object(am, "text_reply", return_value=reply), \
                patch("payload.scripts.review_queue.state_root", return_value=self.root / "state"):
            res = am.run_configured_maintenance(
                self.vault, sel,
                source_clients=["openclaw"],
                home=fake_home,
                state_root=self.state_root,
                trigger="manual",
            )
        self.assertEqual(res["created_notes"], ["Inbox/automatic-notes/Cluster Platform.md"])
        rows = mh.read_history(self.vault, state_root=self.state_root)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["trigger"], "manual")
        self.assertEqual(rows[0]["created_notes"], ["Inbox/automatic-notes/Cluster Platform.md"])
        body = "Deployment cluster runs Kubernetes 1.32 on Hetzner"
        additions = mh.read_additions(self.vault, rows[0])
        rendered = "".join(t for t, _ in mh.detail_segments(rows[0], files_only=True, additions=additions))
        self.assertIn("+  " + body, rendered)
        self.assertNotIn(body, json.dumps(res))
        self.assertNotIn(body, mh.history_path(self.vault, state_root=self.state_root).read_text("utf8"))
        self.assertNotIn(body, am.format_maintenance_report(res))

    def test_changed_lines_match_only_the_selected_write_and_survive_future_appends(self):
        rel = "wiki/projects/River.md"
        path = self.vault / rel
        initial = "---\ntype: project\ntitle: River\n---\n## Updates\n- Old context\n"
        path.write_text(initial, encoding="utf-8")
        receipts = []
        with V.bind_vault(self.vault):
            for i, line in enumerate(("River now supports offline reading", "River supports local exports")):
                run = {}
                result = am._apply_client_proposal(
                    self.vault, am.Queue(self.vault), str(i),
                    dict(title="River", type="project", target="C1", action="update", facts=[line]),
                    "2027-01-01", "auto", id_to_path={"C1": rel}, receipt=run)
                self.assertEqual(result, ("updated", rel))
                # Simulate the nested per-profile receipts in a multi-client run.
                receipts.append(mh.normalize_entry("archive", dict(updated_notes=[rel],
                    runs=[dict(source_client="hermes", runs=[run])])))

        def display(entry, language="en"):
            return "".join(t for t, _ in mh.detail_segments(entry, language, files_only=True,
                           additions=mh.read_additions(self.vault, entry)))

        first = display(receipts[0])
        self.assertIn("+  River now supports offline reading", first)
        self.assertNotIn("Old context", first)
        self.assertNotIn("local exports", first)
        self.assertNotIn("offline reading", display(receipts[1]))
        self.assertIn("local exports", display(receipts[1]))
        self.assertNotIn("offline reading", json.dumps(receipts))
        latest = path.read_text("utf-8")
        path.write_text(latest.replace("offline reading", "unrelated text"), encoding="utf-8")
        self.assertIn("artık okunamıyor", display(receipts[0], "tr"))
        self.assertNotIn("unrelated text", display(receipts[0]))
        path.write_text(latest.replace("type:", "private: true\ntype:"), encoding="utf-8")
        self.assertNotIn("local exports", display(receipts[1]))
        path.unlink()
        self.assertIn("no longer available", display(receipts[1]))

    def test_history_does_not_guess_at_old_edits_or_follow_outside_paths(self):
        rel = "wiki/projects/Atlas.md"
        body = "---\nupdated: 2027-01-01\n---\n## Updates\n- Only the new line\n"
        (self.vault / rel).write_text(body, encoding="utf-8")
        receipt = {"updated_notes": [rel]}
        mh.track_additions(receipt, self.vault, "updated", rel, "", "wrong-revision")
        self.assertNotIn("line_ids", receipt)
        self.assertIn("No added text", "".join(t for t, _ in mh.file_segments(receipt, additions={})))
        mh.track_additions(receipt, self.vault, "updated", rel, "", V._text_rev(body))
        self.assertEqual(mh.read_additions(self.vault, receipt), {("updated", rel): ["- Only the new line"]})
        self.assertEqual(mh.read_additions(self.vault, dict(receipt, dry_run=True)), {})
        self.assertEqual(mh.read_additions(self.vault, dict(receipt, updated_notes=[])), {})
        outside = "../sibling.md"
        (self.root / "sibling.md").write_text(body, encoding="utf-8")
        receipt = dict(updated_notes=[outside], line_ids={"updated": {
            outside: [mh._line_id(outside, "- Only the new line")]}})
        self.assertEqual(mh.read_additions(self.vault, receipt), {("updated", outside): [None]})

    def test_backlinks_and_vault_health_always_return_posix_paths(self):
        a = self.vault / "wiki/projects/Alpha.md"
        b = self.vault / "wiki/projects/Beta.md"
        a.write_text("---\ntype: project\ndate: 2026-12-25\ntags:\n  - project\nai-first: true\n---\n\n## For future agent\nAlpha.\n\nLinks to [[Beta]].\n", encoding="utf-8")
        b.write_text("---\ntype: project\ndate: 2026-12-25\ntags:\n  - project\nai-first: true\n---\n\n## For future agent\nBeta.\n", encoding="utf-8")
        with patch.object(V, "resolve_vault", return_value=self.vault):
            bl = V.backlinks("Beta")
            self.assertEqual(bl["backlinks"], ["wiki/projects/Alpha.md"])
            health = V.vault_health()
            for item in health["orphans"]["sample"]:
                self.assertNotIn("\\", item)


if __name__ == "__main__":
    unittest.main()
