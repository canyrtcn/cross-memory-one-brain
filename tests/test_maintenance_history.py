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
