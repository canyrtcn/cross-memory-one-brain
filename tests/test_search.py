"""Search integration at the boundary between ranking and lifecycle metadata."""
from pathlib import Path
import unittest
from unittest.mock import patch

from payload.mcp import vault_ops
from tests.filesystem import TemporaryDirectory


class SearchLifecycleTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="cm1b-lifecycle-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vault = self.root / "vault"
        self.vault.mkdir()
        for context in (vault_ops.bind_vault(self.vault),
                        patch.object(vault_ops, "cm1b_state_root", return_value=self.root / "state")):
            context.__enter__()
            self.addCleanup(context.__exit__, None, None, None)

    def note(self, path, fields="", body=""):
        (self.vault / path).write_text(
            f"---\ntype: decision\n{fields}\n---\nVelocity routing protocol.\n{body}\n",
            encoding="utf-8",
        )

    def results(self):
        return {r["path"]: r for r in vault_ops.search("velocity routing protocol", semantic=False)}

    def test_only_active_unambiguous_replacements_mark_history(self):
        self.note("Baseline.MD", 'aliases: ["Original Route"]')
        for status in ("draft", "proposed", "rejected", "declined", "archived", "done", "retired",
                       "merged", "deprecated", "superseded", "active"):
            with self.subTest(status=status):
                self.note("Change.md", f"status: {status}", "- supersedes [[Original Route]]")
                rows = self.results()
                self.assertEqual(rows["Baseline.MD"].get("superseded_by"),
                                 "Change.md" if status == "active" else None)
        self.note("Other.md", "aliases: [Original Route]")
        self.assertTrue(all("superseded_by" not in r for r in self.results().values()))

    def test_cycle_and_fenced_examples_leave_both_results_visible(self):
        self.note("Alpha.md", "supersedes: Beta")
        self.note("Beta.md", "", "- supersedes [[./Alpha]]")
        rows = self.results()
        self.assertEqual(set(rows), {"Alpha.md", "Beta.md"})
        self.assertTrue(all("superseded_by" not in r for r in rows.values()))
        self.note("Alpha.md", "", "~~~~\n~~~\n- supersedes [[Beta]]\n~~~~")
        rows = self.results()
        self.assertEqual(rows["Alpha.md"]["superseded_by"], "Beta.md")
        self.assertNotIn("superseded_by", rows["Beta.md"])

    def test_structural_diagnostics_do_not_reorder_unrelated_matches(self):
        self.note("Prime.md", "", "Unique identifier VEL-472. Velocity routing protocol.")
        self.note("Secondary.md", "", "Identifier VEL-4720 is a separate record.")
        baseline = list(self.results())
        self.note("History.md", "supersedes: History")
        self.assertEqual([path for path in self.results() if path in baseline], baseline)
        self.assertEqual(vault_ops.search("VEL-472", semantic=False)[0]["path"], "Prime.md")
