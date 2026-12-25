"""Archive model preferences edit only the selected archive's route."""
import json
from pathlib import Path
from hashlib import sha256
from subprocess import CompletedProcess
import unittest
from unittest.mock import patch

from cm1b_install import maintenance_model as mm
from cm1b_install.maintenance_providers import ModelOption
from cm1b_install.guarded_review import GuardedReview
from payload.scripts.review_queue import ReviewError
from tests.filesystem import TemporaryDirectory


class ArchiveModelTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix="cm1b-inference-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.vault = self.root / "vault"
        self.profile = self.root / "profile"
        for directory in (self.vault, self.profile / "scripts", self.profile / "cache"):
            directory.mkdir(parents=True)

    def test_native_edit_uses_job_id_and_preserves_other_definitions(self):
        before = {"id": "fixture-archive", "name": "Obsidian daily maintenance", "prompt": "fixed prompt",
                  "schedule": {"kind": "cron", "expr": "30 22 * * *"}, "enabled": True,
                  "model": "previous", "provider": "provider", "reasoning_effort": "high"}
        after = dict(before, model="different", reasoning_effort="medium")
        with patch.object(mm, "_guarded_settings", return_value=None), patch.object(mm, "_native_job", side_effect=[
                before, before, before, after]), patch.object(mm.setup, "hermes_cli", return_value=["hermes"]), \
                patch.object(mm.setup, "command_output", side_effect=[
                    CompletedProcess([], 0, "--model --provider --reasoning-effort --unpin", ""),
                    CompletedProcess([], 0, "updated", "")]) as runner:
            prior = mm.model_settings(self.vault, self.profile)
            updated = mm.save_model_settings(self.vault, self.profile, prior, "different", "provider", "medium")
            self.assertEqual((updated.model, updated.effort), ("different", "medium"))
            self.assertEqual(runner.call_args.args, (["hermes", "cron", "edit", before["id"], "--model", "different",
                                                      "--provider", "provider", "--reasoning-effort=medium"], self.profile))

    def test_guarded_preference_requires_matching_verified_provider(self):
        carrier = self.root / "carrier"
        (carrier / "launch").mkdir(parents=True)
        payload = carrier / "writer.py"
        payload.write_bytes(b"fixture provider")
        requirements = {"writer.py": sha256(payload.read_bytes()).hexdigest()}
        store = self.profile / GuardedReview.MANIFEST
        store.write_text(json.dumps({"code_sha256": requirements}), encoding="utf8")
        (self.profile / GuardedReview.LAUNCH).write_text(json.dumps({"launcher": str(carrier / "launch/entry.py")}), encoding="utf8")
        capability = self.root / mm.CAPABILITY
        capability.parent.mkdir(parents=True)
        capability.write_text(json.dumps({"protocol": "cm1b.guarded-maintenance-model.v1", "requires": requirements,
                                          "default": "gemini-fixture-high", "models": ["gemini-fixture-xhigh"]}), encoding="utf8")
        (self.root / "distribution/manifest.json").write_text(json.dumps({"files": {mm.CAPABILITY:
            sha256(capability.read_bytes()).hexdigest()}}), encoding="utf8")
        prior_manifest = store.read_bytes()
        catalog = (ModelOption("gemini-fixture-high", "Fixture High", ("high",)),
                   ModelOption("gemini-fixture-xhigh", "Fixture XHigh", ("xhigh",)))
        with patch.object(GuardedReview, "binding", return_value=("a" * 64, None)), patch.object(
                mm, "model_catalog", return_value=catalog):
            prior = mm.model_settings(self.vault, self.profile, root=self.root)
            self.assertEqual((prior.model, prior.effort), ("gemini-fixture-high", "high"))
            self.assertFalse((self.profile / mm.PREFERENCE).exists())
            saved = mm.save_model_settings(self.vault, self.profile, prior, "gemini-fixture-xhigh", "agy", "xhigh", root=self.root)
            self.assertEqual(saved.model, "gemini-fixture-xhigh")
            self.assertEqual(store.read_bytes(), prior_manifest)
            with self.assertRaisesRegex(ReviewError, "changed"):
                mm.save_model_settings(self.vault, self.profile, prior, "gemini-fixture-high", "agy", "high", root=self.root)
            with self.assertRaisesRegex(ReviewError, "supported by this archive"):
                mm.save_model_settings(self.vault, self.profile, saved, "gemini-fixture-xhigh", "other", "high", root=self.root)
            self.assertEqual(mm.model_settings(self.vault, self.profile, root=self.root), saved)
            cap = json.loads(capability.read_bytes())
            cap["protocol"] = "cm1b.guarded-maintenance-model.v2"
            capability.write_text(json.dumps(cap), encoding="utf8")
            (self.root / "distribution/manifest.json").write_text(json.dumps({"files": {mm.CAPABILITY:
                sha256(capability.read_bytes()).hexdigest()}}), encoding="utf8")
            with patch.object(mm, "discovered_providers", return_value=("agy", "codex-cli")), patch.object(
                    mm, "model_catalog", return_value=(ModelOption("fixture", "Fixture", ("high",)),)):
                prior = mm.model_settings(self.vault, self.profile, root=self.root)
                self.assertIn("codex-cli", prior.providers)
                saved = mm.save_model_settings(self.vault, self.profile, prior, "fixture", "codex-cli", "high",
                                               root=self.root)
                self.assertEqual((saved.provider, saved.model, saved.effort), ("codex-cli", "fixture", "high"))
                self.assertEqual(store.read_bytes(), prior_manifest)
            payload.write_bytes(b"changed provider")
            with self.assertRaisesRegex(ReviewError, "verified provider"):
                mm.model_settings(self.vault, self.profile, root=self.root)

    def test_portable_cm1b_model_settings_work_without_n15recur_or_capability_file(self):
        (self.profile / "profiles/brain").mkdir(parents=True)
        (self.profile / "profiles/brain/config.yaml").write_text("model: test\n", encoding="utf-8")
        catalog = (
            ModelOption("gemini-helium-high", "Gemini Helium (High)", ("high",)),
            ModelOption("gemini-4-neon-xhigh", "Gemini Neon (XHigh)", ("xhigh",)),
        )
        with patch.object(mm.maint, "_state_root", return_value=self.root / "CM1B/maintenance"), \
                patch.object(mm, "discovered_providers", return_value=("agy", "codex-cli", "go-api", "chat-api")), \
                patch.object(mm, "model_catalog", return_value=catalog), \
                patch.object(mm, "_native_job", return_value=None):
            # Even if a guarded binding exists without a legacy maintenance-model.json, never lock into unsupported.
            with patch.object(GuardedReview, "binding", return_value=("a" * 64, None)):
                prior = mm.model_settings(self.vault, self.profile, root=self.root)
            self.assertEqual(prior.backend, "cm1b")
            self.assertIn("agy", prior.providers)
            self.assertIn("brain", prior.hermes_profiles)
            saved = mm.save_model_settings(self.vault, self.profile, prior, "gemini-helium-high", "agy", "high",
                                           hermes_profile="brain", source_client="openclaw", window_days=45,
                                           root=self.root)
            self.assertEqual((saved.backend, saved.provider, saved.model, saved.effort,
                              saved.hermes_profile, saved.source_client, saved.window_days),
                             ("cm1b", "agy", "gemini-helium-high", "high", "brain", "openclaw", 45))
            self.assertEqual(mm.model_settings(self.vault, self.profile, root=self.root), saved)
            reloaded, prof_name, src_client = mm.maint.read_archive_full_config(
                self.vault, state_root=self.root / "CM1B/maintenance"
            )
            self.assertEqual((reloaded.provider, reloaded.model, reloaded.effort, prof_name, src_client),
                             ("agy", "gemini-helium-high", "high", "brain", "openclaw"))
            self.assertEqual(mm.maint.read_archive_window_days(self.vault, state_root=self.root / "CM1B/maintenance"), 45)
            self.assertEqual(mm.maint.parse_window_days("All history"), 0)
            self.assertEqual(mm.maint.parse_window_days("30 gün"), 30)
            self.assertEqual(mm.maint.resolve_hermes_profiles("brain", self.profile),
                             [(self.profile / "profiles/brain").resolve()])

    def test_multi_source_selection_persistence_and_legacy_compatibility(self):
        fake_home = self.root / "multi-home"
        (fake_home / ".openclaw/agents/main/sessions").mkdir(parents=True)
        (fake_home / ".openclaw-work/agents/ops/sessions").mkdir(parents=True)
        (fake_home / ".codex/sessions").mkdir(parents=True)
        (fake_home / ".gemini/antigravity-cli/brain").mkdir(parents=True)
        state_root = self.root / "CM1B/maintenance"
        catalog = (ModelOption("gemini-helium-high", "Gemini Helium (High)", ("high",)),)

        with patch.object(mm.maint, "_state_root", return_value=state_root), \
                patch.object(mm, "discovered_providers", return_value=("agy",)), \
                patch.object(mm, "model_catalog", return_value=catalog), \
                patch.object(mm, "_native_job", return_value=None), \
                patch.object(GuardedReview, "binding", return_value=None):
            # Unconfigured vault without Hermes picks detected non-Hermes sources automatically.
            unconf = mm._portable_settings(self.vault, self.profile, home=fake_home)
            self.assertEqual(unconf.selected_sources, ("openclaw", "codex", "antigravity"))
            det = dict((k, (d, c)) for k, d, c in unconf.detected_sources)
            self.assertEqual(det["openclaw"], (True, 2))
            self.assertEqual(det["codex"], (True, 0))
            self.assertEqual(det["antigravity"], (True, 0))
            self.assertEqual(det["hermes"], (False, 0))

            # Save custom subset: Hermes + Codex + Antigravity
            saved = mm.save_model_settings(
                self.vault, self.profile, unconf, "gemini-helium-high", "agy", "high",
                source_clients=("hermes", "codex", "antigravity"), window_days=30, root=self.root,
            )
            self.assertEqual(saved.selected_sources, ("hermes", "codex", "antigravity"))
            self.assertEqual(saved.source_client, "all")
            self.assertEqual(mm.maint.read_archive_source_clients(self.vault, state_root=state_root),
                             ("hermes", "codex", "antigravity"))

            # Empty source list is rejected cleanly.
            with self.assertRaisesRegex(ReviewError, "at least one"):
                mm.save_model_settings(
                    self.vault, self.profile, saved, "gemini-helium-high", "agy", "high",
                    source_clients=(), root=self.root,
                )

            # Legacy archive-model.json (without source_clients key) remains 100% backward-compatible.
            cfg_path = mm.maint.archive_model_path(self.vault, state_root=state_root)
            legacy_data = json.loads(cfg_path.read_text(encoding="utf-8"))
            legacy_data.pop("source_clients", None)
            legacy_data["source_client"] = "hermes"
            cfg_path.write_text(json.dumps(legacy_data), encoding="utf-8")
            self.assertEqual(mm.maint.read_archive_source_clients(self.vault, state_root=state_root), ("hermes",))
            reloaded = mm.model_settings(self.vault, self.profile, root=self.root)
            self.assertEqual(reloaded.selected_sources, ("hermes",))
            self.assertEqual(reloaded.source_client, "hermes")


if __name__ == "__main__":
    unittest.main()
