"""Deterministic 10-scenario Writing & Curation Quality Benchmark + Stage 4 Verification (CM1B v1.31.0).

Benchmarks all 10 real-world failure classes from the v1.31.0 architectural audit:
1. Pinlist canonical project vs Pinlist.md external Kanban board (2 Pinlist decisions vs WhatsApp board mention)
2. CM1B demo task routed to Cross-Memory One Brain (CM1B)
3. QuotaDeck limit-check note routed to QuotaDeck (not ChatGPT Web Köprüsü)
4. Windows hardware / room automation note routing
5. Hermes STT / dictation (NOT falsely parented to Hermes Antigravity OAuth Kurulum Asistanı)
6. Same-title decisions across two different projects isolated cleanly
7. Person names, short nicknames, and generic words (0 false person links)
8. Supersession cycles (A <-> B) & proposed drafts (0 hidden active decisions + cycle conflicts surfaced)
9. Active / retired / merged / deprecated / superseded lifecycle consistency across router, context, and search
10. Standalone troubleshooting + stale revision refusal + 100% byte-exact grouped batch apply+undo

Also verifies Stage 4 Session Orientation (--session-start text/json), monorepo-safe Git worktrees,
archived/external binding re-validation, bounded MCP JSON envelopes, and legacy project memory preview.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

from cm1b_install import archive_maintenance as am
from cm1b_install import project_context, wiki_gardener
from payload.mcp import knowledge_router, knowledge_schema, project_bindings, server, vault_ops
from tests.filesystem import TemporaryDirectory


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _build_benchmark_vault(vault: Path) -> None:
    _write(
        vault / "wiki/projects/Pinlist Projesi.md",
        "---\ntitle: Pinlist Projesi\ntype: project\ndate: 2026-12-01\ntags:\n  - project\nai-first: true\n---\n\n"
        "## For future agent\nPinlist masaüstü görev ve bildirim uygulaması.\n",
    )
    _write(
        vault / "Pinlist.md",
        "---\nkanban-plugin: board\ncm1b_external_managed: true\n---\n\n## Todo\n- [ ] WhatsApp MCP entegrasyon fikri\n",
    )
    _write(
        vault / "wiki/projects/Cross-Memory One Brain.md",
        "---\ntitle: Cross-Memory One Brain (CM1B)\ntype: project\ndate: 2026-12-01\naliases:\n  - CM1B\n"
        "tags:\n  - project\nai-first: true\n---\n\n## For future agent\nCM1B cross-harness Obsidian memory layer.\n",
    )
    _write(
        vault / "wiki/projects/QuotaDeck.md",
        "---\ntitle: QuotaDeck\ntype: project\ndate: 2026-12-10\ntags:\n  - project\nai-first: true\n---\n\n"
        "## For future agent\nQuotaDeck tracks AI provider quotas in desktop tray.\n",
    )
    _write(
        vault / "wiki/projects/ChatGPT Web Köprüsü.md",
        "---\ntitle: ChatGPT Web Köprüsü\ntype: project\ndate: 2026-12-10\ntags:\n  - project\nai-first: true\n---\n\n"
        "## For future agent\nTarayıcı üzerinden ChatGPT web otomasyon köprüsü.\n",
    )
    _write(
        vault / "wiki/projects/Oda Bekçisi.md",
        "---\ntitle: Oda Bekçisi\ntype: project\ndate: 2026-12-12\ntags:\n  - project\nai-first: true\n---\n\n"
        "## For future agent\nOda Bekçisi Logitech C270 ve OpenCV ile hareket izler.\n",
    )
    _write(
        vault / "wiki/projects/Hermes Antigravity OAuth Kurulum Asistanı.md",
        "---\ntitle: Hermes Antigravity OAuth Kurulum Asistanı\ntype: project\ndate: 2026-12-09\n"
        "tags:\n  - project\nai-first: true\n---\n\n## For future agent\nHermes Antigravity OAuth installer wizard.\n",
    )
    _write(
        vault / "wiki/people/Mert Güngör.md",
        "---\ntitle: Mert Güngör\nkind: person\ntype: note\ndate: 2026-11-15\naliases:\n  - bood\n"
        "tags:\n  - person\nai-first: true\n---\n\n## For future agent\nArkadaş.\n",
    )
    # Supersession cycle A <-> B and proposed successor on C
    _write(
        vault / "wiki/decisions/Cycle Decision A.md",
        "---\ntitle: Cycle Decision A\ntype: decision\ndate: 2026-12-10\nstatus: active\n"
        "project: \"[[Pinlist Projesi]]\"\nsupersedes: \"[[Cycle Decision B]]\"\n"
        "tags:\n  - decision\nai-first: true\n---\n\n## For future agent\nCycle A.\n",
    )
    _write(
        vault / "wiki/decisions/Cycle Decision B.md",
        "---\ntitle: Cycle Decision B\ntype: decision\ndate: 2026-12-11\nstatus: active\n"
        "project: \"[[Pinlist Projesi]]\"\nsupersedes: \"[[Cycle Decision A]]\"\n"
        "tags:\n  - decision\nai-first: true\n---\n\n## For future agent\nCycle B.\n",
    )
    _write(
        vault / "wiki/decisions/Stable Active Decision.md",
        "---\ntitle: Stable Active Decision\ntype: decision\ndate: 2026-12-05\nstatus: active\n"
        "project: \"[[Pinlist Projesi]]\"\ntags:\n  - decision\nai-first: true\n---\n\n"
        "## For future agent\nPinlist uses local SQLite storage.\n",
    )
    _write(
        vault / "wiki/decisions/Draft Replacement Decision.md",
        "---\ntitle: Draft Replacement Decision\ntype: decision\ndate: 2026-12-12\nstatus: proposed\n"
        "project: \"[[Pinlist Projesi]]\"\nsupersedes: \"[[Stable Active Decision]]\"\n"
        "tags:\n  - decision\nai-first: true\n---\n\n## For future agent\nProposed draft only.\n",
    )
    _write(
        vault / "wiki/decisions/Retired Old Policy.md",
        "---\ntitle: Retired Old Policy\ntype: decision\ndate: 2026-11-01\nstatus: retired\n"
        "project: \"[[Pinlist Projesi]]\"\ntags:\n  - decision\nai-first: true\n---\n\n"
        "## For future agent\nOld retired policy.\n",
    )


class WritingQualityBenchmarkTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory(prefix="cm1b-write-bench-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.vault = self.root / "vault"
        self.state = self.root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        _build_benchmark_vault(self.vault)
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

    def test_10_scenario_writing_quality_release_gates(self) -> None:
        # Scenarios 1–5 & 7 & 10: Recall@5, auto ownership precision, 0 false person links, 0 external mutations!
        routing_cases = [
            # (title, body, note_type, expected_home_in_top5, expected_auto_parent, forbidden_parents)
            (
                "Pinlist AI, Takvim ve Obsidian Entegrasyon Kararları",
                "Pinlist uygulaması takvim ve Obsidian notlarını yerel JSON ile eşitler.",
                "decision",
                "wiki/projects/Pinlist Projesi.md",
                "wiki/projects/Pinlist Projesi.md",
                {"Pinlist.md"},
            ),
            (
                "Pinlist Arayüz ve Tema Tercihleri",
                "Pinlist koyu temayı ve minimal pencere kenarını kullanır.",
                "preference",
                "wiki/projects/Pinlist Projesi.md",
                "wiki/projects/Pinlist Projesi.md",
                {"Pinlist.md"},
            ),
            (
                "WhatsApp MCP entegrasyon fikri",
                "WhatsApp MCP fikri daha sonra bakılmak üzere Pinlist görev panosuna eklendi.",
                "note",
                None,
                None,
                {"Pinlist.md", "wiki/projects/Pinlist Projesi.md"},
            ),
            (
                "CM1B GitHub Video Demo",
                "CM1B için kısa ürün tanıtım videosu kaydı planlandı.",
                "note",
                "wiki/projects/Cross-Memory One Brain.md",
                "wiki/projects/Cross-Memory One Brain.md",
                {"Pinlist.md"},
            ),
            (
                "QuotaDeck Limit Kontrol Yenileme Süresi",
                "QuotaDeck 5 saatlik ve haftalık kota çubuklarını 3 dakikada bir günceller.",
                "decision",
                "wiki/projects/QuotaDeck.md",
                "wiki/projects/QuotaDeck.md",
                {"wiki/projects/ChatGPT Web Köprüsü.md"},
            ),
            (
                "Oda Bekçisi OpenCV Hareket Eşiği",
                "Oda Bekçisi C270 kamerasında gece yanlış alarmı azaltmak için eşik 25 yapıldı.",
                "decision",
                "wiki/projects/Oda Bekçisi.md",
                "wiki/projects/Oda Bekçisi.md",
                set(),
            ),
            (
                "Hermes STT Whisper'dan Gemini Transcribe Geçişi",
                "Hermes sesli dikte motoru lokal Whisper yerine Gemini Transcribe 1 kullanıyor.",
                "decision",
                None,
                None,
                {"wiki/projects/Hermes Antigravity OAuth Kurulum Asistanı.md"},
            ),
            (
                "ChatGPT limit kontrolü skill notu",
                "ChatGPT kullanım limitini sorgulayan hafif CLI betiği.",
                "note",
                None,
                None,
                {"wiki/projects/ChatGPT Web Köprüsü.md"},
            ),
            (
                "Good bood style audio calibration note",
                "Calibrated desktop microphone gain and bood-like noise floor threshold.",
                "note",
                None,
                None,
                {"wiki/people/Mert Güngör.md"},
            ),
            (
                "Windows 127.0.0.1:1455 winnat port çakışması çözümü",
                "net stop winnat ardından net start winnat komutu port rezervasyonunu çözdü.",
                "troubleshooting",
                None,
                None,
                {"wiki/projects/Pinlist Projesi.md", "wiki/people/Mert Güngör.md"},
            ),
        ]

        recall_hits = 0
        recall_total = 0
        auto_parent_correct = 0
        auto_parent_total = 0
        false_person_links = 0

        for title, body, ntype, exp_top5, exp_parent, forbidden in routing_cases:
            prep = knowledge_router.prepare_write(self.vault, body, title=title, note_type=ntype, limit=5)
            cand_paths = [c["path"] for c in prep["candidates"][:5]]
            rec = prep["recommendation"]
            chosen_parent = rec.get("parent_path") if rec.get("confidence") == "high" and not rec.get("requires_review") else None
            if exp_top5 is not None:
                recall_total += 1
                if exp_top5 in cand_paths:
                    recall_hits += 1
            if chosen_parent is not None:
                auto_parent_total += 1
                if chosen_parent == exp_parent:
                    auto_parent_correct += 1
            if exp_parent is not None:
                self.assertEqual(chosen_parent, exp_parent, f"case={title} rec={rec}")
            self.assertNotIn(chosen_parent, forbidden, f"forbidden parent on {title}: {chosen_parent}")
            if any(c["role"] == "person" for c in prep["candidates"]) and "Mert" not in title:
                false_person_links += 1

        recall_at_5 = recall_hits / max(1, recall_total)
        auto_precision = auto_parent_correct / max(1, auto_parent_total)
        self.assertGreaterEqual(recall_at_5, 0.95, f"Recall@5={recall_at_5:.2%}")
        self.assertGreaterEqual(auto_precision, 0.99, f"Auto precision={auto_precision:.2%}")
        self.assertEqual(false_person_links, 0)

        # Scenario 6: Same-title decisions across two different projects isolated cleanly.
        recs = [{"id": 1, "role": "user", "content": "Pinlist release schedule is Monday. CM1B release schedule is Friday."}]
        valid_props, _ = am.validate_proposals([
            {"action": "create", "project": "P1", "title": "Release schedule", "type": "decision",
             "summary": "Pinlist Monday", "facts": ["Pinlist release schedule is Monday"]},
            {"action": "create", "project": "P2", "title": "Release schedule", "type": "decision",
             "summary": "CM1B Friday", "facts": ["CM1B release schedule is Friday"]},
        ], recs)
        self.assertEqual(len(valid_props), 2)

        # Scenarios 8 & 9: Supersession cycles & proposed drafts NEVER hide active decisions; retired excluded!
        ctx = project_bindings.build_project_context(
            self.vault, project="wiki/projects/Pinlist Projesi.md", state_root=self.state,
        )
        active_dec_paths = {d["path"] for d in ctx["active_decisions"]}
        self.assertIn("wiki/decisions/Cycle Decision A.md", active_dec_paths)
        self.assertIn("wiki/decisions/Cycle Decision B.md", active_dec_paths)
        self.assertIn("wiki/decisions/Stable Active Decision.md", active_dec_paths)
        self.assertNotIn("wiki/decisions/Draft Replacement Decision.md", active_dec_paths)
        self.assertNotIn("wiki/decisions/Retired Old Policy.md", active_dec_paths)
        self.assertTrue(ctx["supersession_conflicts"])

        # External board mutation gate == 0
        orig_board = (self.vault / "Pinlist.md").read_text(encoding="utf-8")
        self.assertIn("error", vault_ops.update_note("Pinlist.md", append="- blocked"))
        self.assertEqual((self.vault / "Pinlist.md").read_text(encoding="utf-8"), orig_board)

        # Stale revision acceptance == 0 & Batch apply+undo byte integrity == 100%
        note_rel = "Inbox/automatic-notes/Pinlist Tema Notu.md"
        _write(
            self.vault / note_rel,
            "---\ntitle: Pinlist Tema Notu\ntype: preference\ndate: 2026-12-26\ntags:\n  - preference\nai-first: true\n---\n\n"
            "## For future agent\nPinlist tema rengi koyu gri olarak ayarlandı.\n",
        )
        orig_note = (self.vault / note_rel).read_text(encoding="utf-8")
        vault_ops.invalidate_entity_index()
        self.assertIn("error", vault_ops.update_note(note_rel, append="- stale", expected_rev="000000000000"))

        plan = wiki_gardener.plan_garden(self.vault, selection=None, force_rescan=True, state_root=self.state)
        op = next(o for o in plan["operations"] if o["source_path"] == note_rel)
        applied = wiki_gardener.apply_garden_plan(self.vault, plan["plan_id"], op_ids=[op["op_id"]], state_root=self.state)
        self.assertEqual(applied["applied"], 1, applied)
        undone = wiki_gardener.undo_garden_batch(self.vault, applied["batch_id"], apply=True, state_root=self.state)
        self.assertEqual(undone["undone"], 1, undone)
        self.assertEqual((self.vault / note_rel).read_text(encoding="utf-8"), orig_note)

    def test_stage4_monorepo_worktree_revalidation_session_orientation_and_bounded_envelope(self) -> None:
        git = shutil.which("git")
        if not git:
            self.skipTest("git not available")
        repo = self.root / "mono"
        wt = self.root / "mono-wt"
        (repo / "api").mkdir(parents=True)
        (repo / "web").mkdir(parents=True)
        addr = "bench" + chr(64) + "example.invalid"
        env = {**os.environ, "GIT_AUTHOR_NAME": "Bench", "GIT_AUTHOR_EMAIL": addr,
               "GIT_COMMITTER_NAME": "Bench", "GIT_COMMITTER_EMAIL": addr}
        subprocess.run([git, "init", "-b", "main"], cwd=repo, check=True, capture_output=True, env=env)
        (repo / "api" / "app.py").write_text("x = 1\n", encoding="utf-8")
        (repo / "web" / "index.html").write_text("hi\n", encoding="utf-8")
        subprocess.run([git, "add", "."], cwd=repo, check=True, capture_output=True, env=env)
        subprocess.run([git, "commit", "-m", "init"], cwd=repo, check=True, capture_output=True, env=env)
        subprocess.run([git, "worktree", "add", "-b", "feat", str(wt)], cwd=repo, check=True, capture_output=True, env=env)

        # M15: Bind repo/api to Pinlist -> wt/api MUST match Pinlist, wt/web MUST NOT match Pinlist!
        project_bindings.add_binding(self.vault, repo / "api", "wiki/projects/Pinlist Projesi.md", state_root=self.state)
        hit_api = project_bindings.resolve_workspace(self.vault, wt / "api", state_root=self.state)
        self.assertIsNotNone(hit_api)
        self.assertEqual(hit_api["project_path"], "wiki/projects/Pinlist Projesi.md")
        self.assertEqual(hit_api["match_type"], "git_worktree")
        hit_web = project_bindings.resolve_workspace(self.vault, wt / "web", state_root=self.state)
        self.assertIsNone(hit_web)

        # Session orientation brief (text + json) + bounded MCP envelope!
        orient_txt = project_context.format_session_orientation(
            self.vault, wt / "api", fmt="text", max_chars=900, state_root=self.state,
        )
        self.assertIn("Pinlist Projesi", orient_txt)
        self.assertIn("obsidian_prepare_write", orient_txt)
        self.assertLessEqual(len(orient_txt), 900)
        # Unbound wt/web produces empty orientation (zero noise!).
        self.assertEqual(
            project_context.format_session_orientation(self.vault, wt / "web", fmt="text", state_root=self.state),
            "",
        )

        # Bounded MCP JSON envelope on obsidian_project_context!
        raw_mcp = server.obsidian_project_context(project="wiki/projects/Pinlist Projesi.md", max_chars=500)
        self.assertLessEqual(len(raw_mcp), 2200)

        # Legacy Git project memory read-only migration preview (zero mutations!).
        git_common = (repo / ".git").resolve()
        legacy_meta = git_common / "cm1b-project.json"
        legacy_meta.write_text(json.dumps({"project_id": "pinlist-legacy"}), encoding="utf-8")
        preview = project_context.preview_legacy_migration(self.vault, repo / "api", state_root=self.state)
        self.assertTrue(preview["legacy_found"])
        self.assertTrue(preview["read_only_preview"])
        self.assertEqual(preview["legacy_memory_path"], "wiki/projects/pinlist-legacy/memory.md")
        self.assertEqual(preview["migration_action"], "keep_git_checkpoint_capability_under_canonical_binding")

        # M16: If bound project is later archived, resolve_workspace refuses it and context reports binding_invalid!
        _write(
            self.vault / "wiki/projects/Pinlist Projesi.md",
            "---\ntitle: Pinlist Projesi\ntype: project\ndate: 2026-12-01\nstatus: archived\n"
            "tags:\n  - project\nai-first: true\n---\n\n## For future agent\nArchived.\n",
        )
        vault_ops.invalidate_entity_index()
        self.assertIsNone(project_bindings.resolve_workspace(self.vault, repo / "api", state_root=self.state))
        ctx_archived = project_bindings.build_project_context(
            self.vault, workspace=str(repo / "api"), state_root=self.state,
        )
        self.assertFalse(ctx_archived["bound"])
        self.assertEqual(ctx_archived["resolution_source"], "binding_invalid")
        self.assertIn("archived", ctx_archived["binding_invalid_reason"])


if __name__ == "__main__":
    unittest.main()
