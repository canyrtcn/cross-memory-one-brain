"""P1 regressions: isolated temporary vaults and SQLite/state files only.

Run with the installed MCP Python (mcp<2). No gateway or cron writes.
"""
import contextlib
from hashlib import sha256
import importlib.util
import io
import json
import os
from pathlib import Path, PureWindowsPath
import sqlite3
import sys
import unittest
from unittest import mock

from payload.mcp import vault_ops as V
from tests.filesystem import TemporaryDirectory
from tools.build_supplemental_index import build_index


DEDUPE = Path(__file__).resolve().parents[1] / "payload" / "scripts" / "session_dedupe.py"


class Corroboration(unittest.TestCase):
    def test_math_precision_and_mismatched_vectors(self):
        self.assertEqual(V._dot([1.0], [1.0, 2.0]), 0.0)
        self.assertAlmostEqual(V._dot([0.3, 0.4], [0.3, 0.4]), 0.25)

    def test_move_only_substantively_supported_passages(self):
        pairs = [({"path": p}, None) for p in "abcdefg"]
        lexical = dict(zip("abcfedg", range(7)))
        semantic = dict(zip("gafbecd", range(7)))
        support = {p: {"one", "two"} for p in lexical}
        support["f"] = {"one", "two", "three"}
        coverage = {p: (len(v), len(v)) for p, v in support.items()}

        def run():
            return "".join(row["path"] for row, _ in V._corroborated_page(
                pairs, lexical, semantic, coverage, support))
        moved = run()
        self.assertEqual(moved[:2], "ab")
        self.assertIn("f", moved[:5])
        self.assertEqual(set(moved), set("abcdefg"))
        missing = semantic.pop("f")
        self.assertEqual(run(), "abcdefg")
        semantic["f"] = missing
        support["f"] = {"one", "three", "four"}
        self.assertEqual(run(), "abcdefg")

    def test_preserve_channel_leader_and_witness_set(self):
        pairs = [({"path": p}, None) for p in "abcdef"]
        support = {p: {p} for p in "abcdef"}
        support["f"] = {"c", "f", "g"}
        ranked = V._corroborated_page(pairs, dict(zip("cfabde", range(6))),
                                       dict(zip("abfdec", range(6))),
                                       {p: (len(v), len(v)) for p, v in support.items()}, support)
        self.assertEqual(pairs, ranked)


class VaultP1(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(prefix="obsidian-p1-")
        self.root = Path(self.tmp.name).resolve()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"HOME": str(self.root), "USERPROFILE": str(self.root),
                                           "LOCALAPPDATA": str(self.root / "local")})
        env.start()
        self.addCleanup(env.stop)
        self.patch = mock.patch.object(V, "resolve_vault", return_value=self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.bk = mock.patch.object(V, "_bookkeep", return_value={"written": True})
        self.bk.start()
        self.addCleanup(self.bk.stop)

    def put(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def test_search_keeps_compound_identifiers_ahead_of_partial_matches(self):
        self.put("wiki/Checklist 417.md", "Unrelated shift checklist.")
        self.put("wiki/Cutover.md", "Change NWC-417 schedules the pilot.")
        self.put("wiki/Larger ticket.md", "Change NWC-4170 ran last year.")
        self.put("wiki/Extraction.md", "Inspection witness sheet EX-71.")
        self.put("wiki/Another sheet.md", "Inspection witness sheet EX-710.")

        short, = V.search("ex-71", semantic=False)
        self.assertEqual(short["path"], "wiki/Extraction.md")
        self.assertEqual(short["match"], "exact")
        self.assertIn("ex-71", short["matched_terms"])
        self.assertIn("EX-71", short["snippet"])
        with mock.patch.object(V, "_semantic_fuse") as fuse:
            first = V.search("what changed for NWC-417", limit=5, semantic=True, evidence=True)[0]
            self.assertEqual(first["path"], "wiki/Cutover.md")
            fuse.assert_not_called()

    def test_passage_checks_person_event_and_time_against_one_source_line(self):
        fact = "İdil tamamladı: cihaz devri, 2026-06-12."
        note = self.put("wiki/Project.md", "---\ntitle: Device handoff\n---\n"
                        "Idil planned the pilot.\n"
                        "Mert tamamladı: cihaz devri, 2026-06-12.\n\n" + fact)
        focus = {"person": "İdil", "event": "cihaz devri", "time": "2026-06-12"}
        query = "cihaz devri"
        baseline = V.search(query, semantic=False)
        matched, = V.search(query, semantic=False, passage=focus)
        quote = matched.pop("passage")
        self.assertEqual([matched], baseline)
        self.assertEqual(quote["text"], fact)
        actual = V.read_note(matched["path"], offset=quote["start"], limit=quote["end"] - quote["start"])
        self.assertEqual((actual["rev"], actual["content"]), (quote["rev"], fact))
        note.write_text("İdil tamamladı: cihaz devri, 2026-06-13.", encoding="utf-8")
        unmatched, = V.search(query, semantic=False, passage=focus)
        self.assertNotIn("passage", unmatched)
        for unsuitable in (
            "Idil tamamladı: cihaz devri, 2026-06-12.",
            "Mert tamamladı: cihaz devri, 2026-06-12. İdil toplantıyı izledi.",
            "İdil tamamladı: cihaz devri, 2026-06-12-1.",
        ):
            with self.subTest(unsuitable=unsuitable):
                note.write_text(unsuitable, encoding="utf-8")
                result, = V.search(query, semantic=False, passage=focus)
                self.assertNotIn("passage", result)
        with_marker = "> assistant: \n> " + fact
        note.write_text(with_marker, encoding="utf-8")
        result, = V.search(query, semantic=False, passage=focus)
        self.assertEqual(result["passage"]["text"], with_marker)
        note.write_text("> assistant: " + "olası " * 300 + fact, encoding="utf-8")
        result, = V.search(query, semantic=False, passage=focus)
        self.assertNotIn("passage", result)

    def test_passage_limits_quotes_and_uses_only_the_scoped_note_body(self):
        paragraph = "pilot " + "ölçüm " * 126 + "pilot ölçüm tamamlandı."
        self.put("wiki/alpha/Pilot.md", "---\ntitle: Riley, pilot, 2026-06-12\n---\n"
                 + paragraph + "\n\n" + "ölçüm " * 450)
        self.put("wiki/beta/Pilot.md", "Riley completed the pilot on 2026-06-12.")
        matches = V.search("pilot", semantic=False, folder="wiki/alpha", passage={"event": "pilot"})
        result, = matches
        quote = result["passage"]
        self.assertLessEqual(len(quote["text"].encode("utf-8")), 1200)
        self.assertEqual(quote["text"], paragraph)
        self.assertNotIn("title:", quote["text"])
        self.assertEqual(V.read_note(result["path"])["content"][quote["start"]:quote["end"]], quote["text"])
        anchored, = V.search("pilot", semantic=False, folder="wiki/alpha",
                             passage={"person": "Riley", "event": "pilot", "time": "2026-06-12"})
        self.assertNotIn("passage", anchored)
        with self.assertRaises(ValueError):
            V.search("pilot", semantic=False, passage={"speaker": "Riley"})
        with self.assertRaises(ValueError):
            V.search("pilot", semantic=False, passage={})

    def test_passage_leaves_unconfirmed_and_superseded_current_matches_as_snippets(self):
        draft = self.put("wiki/Pilot draft.md", "---\nstatus: pending-review\n---\nThe current pilot is in Cedar.")
        previous = self.put("wiki/Old pilot.md", "The current pilot is in Ash.")
        active = self.put("wiki/Pilot update.md", "---\nsupersedes: '[[Old pilot]]'\n---\nThe current pilot is in Elm.")
        results = {Path(row["path"]).name: row for row in V.search(
            "current pilot", semantic=False, passage={"event": "pilot"})}
        self.assertNotIn("passage", results[draft.name])
        self.assertNotIn("passage", results[previous.name])
        self.assertEqual(results[active.name]["passage"]["text"], "The current pilot is in Elm.")

    def test_search_refreshes_an_atomic_replacement_with_the_same_mtime_and_size(self):
        note = self.put("wiki/Relay.md", "Fixture ticket EX-71.")
        self.assertTrue(V.search("EX-71", semantic=False))
        original = note.stat()
        replacement = self.put("replacement.tmp", "Fixture ticket EX-72.")
        os.utime(replacement, ns=(original.st_atime_ns, original.st_mtime_ns))
        os.replace(replacement, note)
        self.assertEqual(note.stat().st_mtime_ns, original.st_mtime_ns)
        self.assertEqual(note.stat().st_size, original.st_size)
        self.assertFalse(V.search("EX-71", semantic=False))
        self.assertEqual(V.search("EX-72", semantic=False)[0]["path"], "wiki/Relay.md")

    def test_lexical_passages_refresh_and_respect_the_scanned_scope(self):
        with contextlib.closing(sqlite3.connect(":memory:")) as db:
            try:
                db.execute("CREATE VIRTUAL TABLE fixture USING fts5(text)")
            except sqlite3.OperationalError:
                self.skipTest("SQLite FTS5 is unavailable")
        alpha = self.put("wiki/alpha/Watch.md", "The network relay sends an alert.")
        self.put("wiki/beta/Watch.md", "The network relay has a separate runbook.")
        scope = alpha.parent

        def matches(words, folder=scope):
            notes = {note.relative: V._scan_entry(note, self.root) for note in V._scan_notes(self.root, folder=folder)}
            return V._lexical_passages(self.root, folder, notes, words, 10)

        self.assertEqual(matches(("network",)), ["wiki/alpha/Watch.md"])
        connection = V._section_indexes[self.root, scope].db
        self.assertEqual(matches(("network",), self.root / "wiki/beta"), ["wiki/beta/Watch.md"])
        info = alpha.stat()
        replacement = self.put("replacement.tmp", "The gateway relay sends an alert.")
        os.utime(replacement, ns=(info.st_atime_ns, info.st_mtime_ns))
        os.replace(replacement, alpha)
        self.assertEqual(matches(("network",)), [])
        self.assertEqual(matches(("gateway",)), ["wiki/alpha/Watch.md"])
        self.assertIs(V._section_indexes[self.root, scope].db, connection)
        alpha.unlink()
        self.assertEqual(matches(("gateway",)), [])

    def test_lexical_tail_preserves_prefix_and_requires_a_live_query_anchor(self):
        for i in range(11):
            self.put(f"wiki/Sensor oxide procedure {i}.md", "A sensor oxide maintenance guide.")
        extra = "wiki/Archive.md"
        self.put(extra, "Oxidation is documented in an old lab report.")
        with mock.patch.object(V, "_search_engine", None):
            with mock.patch.object(V, "_lexical_passages", return_value=[]):
                original = V.search("sensor oxide", semantic=False)
            self.assertEqual(len(original), 10)
            with mock.patch.object(V, "_lexical_passages", return_value=[extra]):
                self.assertEqual(V.search("sensor oxide", semantic=False), original)
                self.put(extra, "The sensor failed during an early field trial.")
                ranked = V.search("sensor oxide", semantic=False)
                self.assertEqual(ranked[:5], original[:5])
                self.assertEqual(len(ranked), 10)
                self.assertIn(extra, [row["path"] for row in ranked])
                self.put(extra, "---\nstatus: superseded\n---\nThe sensor failed during an early field trial.")
                self.assertEqual(V.search("sensor oxide", semantic=False), original)

    def test_search_scans_the_newest_eligible_note_after_external_changes(self):
        def put(rel, day):
            note = self.put(rel, "An identical routing checklist.")
            os.utime(note, (day, day))
            return note

        put("wiki/Older.md", 1_600_000_000)
        fresh = put("wiki/Newer.md", 1_600_000_100)
        put(".obsidian/Settings.md", 1_600_000_200)
        put("wiki/Local Templates/Checklist.md", 1_600_000_300)
        put("wiki/Sketch.excalidraw.md", 1_600_000_400)
        with mock.patch.object(V, "_MAX_FILES_SCANNED", 1), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(V.search("routing", semantic=False)[0]["path"], "wiki/Newer.md")
            fresh.unlink()
            self.assertEqual(V.search("routing", semantic=False)[0]["path"], "wiki/Older.md")
            put("wiki/New folder/Later.md", 1_600_000_500)
            self.assertEqual(V.search("routing", semantic=False)[0]["path"], "wiki/New folder/Later.md")

    def test_semantic_index_uses_live_eligible_note_paths(self):
        present = self.put("wiki/Present.md", "A walk through the quarry.")
        self.put(".obsidian/Settings.md", "Excluded fixture contents.")
        with TemporaryDirectory(prefix="cm1b-search-outside-") as outside:
            external = Path(outside) / "Outside.md"
            external.write_text("date: 2026-01-01", encoding="utf-8")
            self.put(V._SEMANTIC_INDEX_FILE, json.dumps({"notes": {
                "wiki/Removed.md": {"vec": [1.0, 0.0]},
                ".obsidian/Settings.md": {"vec": [1.0, 0.0]},
                str(external): {"vec": [1.0, 0.0]},
                present.as_posix(): {"vec": [1.0, 0.0]},
                "wiki/Present.md": {"vec": [0.8, 0.6]},
            }}))
            with mock.patch.object(V, "_embed_query", return_value=[1.0, 0.0]):
                results = V.search("mountain ridge", semantic=True)
                self.assertEqual(V.search("mountain ridge", semantic=True, evidence=True), results)
        self.assertEqual([row["path"] for row in results], ["wiki/Present.md"])

    def test_scoped_search_filters_before_the_scan_limit(self):
        alpha = "wiki/projects/alpha/Decision.md"
        beta = "wiki/projects/alpha-next/Decision.md"
        older = self.put(alpha, "Decision ENG-426 is current in alpha.")
        newer = self.put(beta, "Decision ENG-426 is current in alpha-next.")
        os.utime(older, (1_600_000_000, 1_600_000_000))
        os.utime(newer, (1_600_000_100, 1_600_000_100))
        with mock.patch.object(V, "_MAX_FILES_SCANNED", 1), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(V.search("ENG-426", semantic=False)[0]["path"], beta)
            only, = V.search("ENG-426", folder="wiki/projects/alpha/", semantic=False)
            self.assertEqual(only["path"], alpha)

    def test_scoped_evidence_only_uses_notes_inside_the_folder(self):
        lexical = "wiki/projects/alpha/Cobalt Relay.md"
        semantic = "wiki/projects/alpha/Supporting Note.md"
        other = "wiki/projects/beta/Other.md"
        self.put(lexical, "The cobalt relay is installed.")
        self.put(semantic, "Bench validation ran in alpha.")
        self.put(other, "Cobalt relay cobalt relay.")
        self.put(V._SEMANTIC_INDEX_FILE, json.dumps({"notes": {
            other: {"vec": [1.0, 0.0]},
            "wiki/projects/alpha/../beta/Other.md": {"vec": [1.0, 0.0]},
            semantic: {"vec": [0.8, 0.6]},
        }}))
        with mock.patch.object(V, "_embed_query", return_value=[1.0, 0.0]) as embed:
            results = V.search("cobalt relay", folder="wiki/projects/alpha",
                               limit=5, semantic=True, evidence=True)
        embed.assert_called_once()
        self.assertEqual([row["path"] for row in results], [lexical, semantic])

    def test_unknown_or_unsafe_search_folders_never_fall_back_to_whole_vault(self):
        self.put("wiki/projects/alpha/Decision.md", "Cobalt relay decision.")
        self.assertEqual(V.search("cobalt relay", folder="wiki/projects/absent"), [])
        for folder in ("", ".", "wiki/projects/../projects", ".obsidian", "wiki/Local Templates",
                       str(self.root / "wiki"), str(PureWindowsPath("D:", "/", "another-vault"))):
            with self.subTest(folder=folder), self.assertRaises(ValueError):
                V.search("cobalt relay", folder=folder)

    def test_evidence_search_mixes_sources_with_one_embedding(self):
        query = "cobalt relay"
        lexical_head = "wiki/Cobalt Relay.md"
        lexical_other = "wiki/Checklist.md"
        semantic_head = "wiki/Hardware.md"
        semantic_other = "wiki/Transcript.md"
        self.put(lexical_head, "The cobalt relay is installed.")
        self.put(lexical_other, "Inspect the cobalt relay.")
        self.put(semantic_head, "A switch used in the field.")
        self.put(semantic_other, "Yesterday's review of the switch.")
        self.put(V._SEMANTIC_INDEX_FILE, json.dumps({"notes": {
            semantic_head: {"vec": [1.0, 0.0]},
            semantic_other: {"vec": [0.8, 0.6]},
        }}))
        with mock.patch.object(V, "_embed_query", return_value=[1.0, 0.0]) as embed:
            results = V.search(query, limit=3, semantic=True, evidence=True)
            embed.assert_called_once()
            self.assertEqual([row["path"] for row in results],
                             [lexical_head, semantic_head, lexical_other])
            self.assertNotIn("score", results[0])
            ordinary = V.search(query, limit=1, semantic=True)
            self.assertEqual(ordinary[0]["path"], semantic_head)
            self.assertEqual(V.search(query, limit=1, semantic=True, evidence=True), ordinary)
        with mock.patch.object(V, "_embed_query", return_value=None):
            self.assertEqual(V.search(query, semantic=True, evidence=True),
                             V.search(query, semantic=False))

    def test_evidence_search_respects_supersession_across_sources(self):
        old = "wiki/Old Plan.md"
        replacement = "wiki/New Plan.md"
        self.put(old, "The cobalt relay is installed.")
        self.put(replacement, '---\nsupersedes: "[[Old Plan]]"\n---\nUse the new switch.')
        self.put(V._SEMANTIC_INDEX_FILE, json.dumps({"notes": {replacement: {"vec": [1.0, 0.0]}}}))
        with mock.patch.object(V, "_embed_query", return_value=[1.0, 0.0]):
            results = V.search("cobalt relay", limit=2, semantic=True, evidence=True)
        self.assertEqual([row["path"] for row in results], [replacement, old])

    def test_answer_sources_reward_agreement_without_reordering_search(self):
        paths = [f"wiki/Field {i}.md" for i in range(11)]
        for path in paths:
            self.put(path, "A relay was installed in the field.")
        self.put(paths[-1], "---\nstatus: pending-review\n---\nCobalt relay.")
        self.put(V._SEMANTIC_INDEX_FILE, json.dumps({
            "notes": {path: {"vec": [1.0, i / 10]} for i, path in enumerate(reversed(paths))},
        }))
        with mock.patch.object(V, "_embed_query", return_value=[1.0, 0.0]) as embed:
            ordinary = V.search("cobalt relay", limit=10, evidence=True, semantic=True)
            embed.reset_mock()
            plan = []
            planned = V.search("cobalt relay", limit=10, evidence=True, semantic=True, _answer_paths=plan)
            embed.assert_called_once()
        self.assertEqual(ordinary, planned)
        self.assertEqual(len(plan), 5)
        self.assertNotIn(paths[-1], plan)
        self.assertEqual(V._answer_source_paths(["a", "b", "c", "d"], ["e", "d", "f", "b"], 3),
                         ["b", "d", "a"])

    def test_supplemental_search_preserves_prefix_and_rechecks_source_bytes(self):
        paths = [f"wiki/Field {i:02}.md" for i in range(10)]
        for path in paths:
            self.put(path, "Cobalt relay procedures.")
        extra = "wiki/Independent.md"
        note = self.put(extra, "A switch operated in a separate circuit.")
        draft = "wiki/Suggested.md"
        self.put(draft, "---\nstatus: pending-review\n---\nA suggested procedure.")
        self.put(V._SEMANTIC_INDEX_FILE, json.dumps({
            "notes": {path: {"vec": [1.0, i / 10]} for i, path in enumerate(paths)},
        }))
        index = self.put(V._SUPPLEMENTAL_INDEX_FILE, json.dumps({
            "format": "embeddinggemma", "model": "local-embedding", "version": 1,
            "source_sha256": {p: sha256((self.root / p).read_bytes()).hexdigest() for p in (extra, draft)},
            "notes": {extra: {"vec": [0.8, 0.6]}, draft: {"vec": [1.0, 0.0]}},
        }))
        os.utime(index, (1_800_000_000, 1_800_000_000))
        endpoint = {"OBSIDIAN_SUPPLEMENTAL_EMBED_URL": "http://127.0.0.1:8800"}
        with mock.patch.object(V, "_embed_query", return_value=[1.0, 0.0]):
            with mock.patch.dict(os.environ, {"OBSIDIAN_SUPPLEMENTAL_EMBED_URL": ""}):
                ordinary = V.search("cobalt relay", semantic=True)
            with mock.patch.dict(os.environ, endpoint), mock.patch.object(
                    V, "_local_embeddings", return_value=[[1.0, 0.0]]) as embed:
                completed = V.search("cobalt relay", semantic=True)
                self.assertEqual(completed[:-1], ordinary[:-1])
                self.assertEqual(completed[-1]["path"], extra)
                embed.assert_called_once()
                embed.reset_mock()
                self.assertEqual(V.search("cobalt relay", limit=9, semantic=True), ordinary[:9])
                V.search("current cobalt relay", semantic=True)
                embed.assert_not_called()

                def change(*args, **kwargs):
                    note.write_text("A revised switch circuit.", encoding="utf-8")
                    return [[1.0, 0.0]]

                embed.side_effect = change
                self.assertEqual(V.search("cobalt relay", semantic=True), ordinary)
                embed.reset_mock(side_effect=True)
                self.assertEqual(V.search("cobalt relay", semantic=True), ordinary)
                embed.assert_not_called()

    def test_supplemental_index_is_incremental_and_keeps_the_previous_bytes_on_failure(self):
        note = self.put("wiki/Relay.md", "---\ntitle: Fixture heading\n---\nThe relay is ready.")
        draft = self.put("wiki/Draft.md", "---\nstatus: draft\n---\nUnconfirmed text.")
        endpoint = "http://127.0.0.1:8800"
        target = self.root / V._SUPPLEMENTAL_INDEX_FILE
        with mock.patch.object(V, "_local_embeddings", return_value=[[1.0, 0.0]]) as embed:
            self.assertEqual(build_index(self.root, endpoint, "fixture", "embeddinggemma")["indexed"], 1)
            embed.assert_called_once_with(endpoint, "fixture", ["title: Relay | text: The relay is ready."], timeout=30)
            original = target.read_bytes()
            note_before = note.read_bytes()
            draft_before = draft.read_bytes()
            embed.reset_mock()
            self.assertEqual(build_index(self.root, endpoint, "fixture", "embeddinggemma")["reused"], 1)
            embed.assert_not_called()
            self.assertEqual(target.read_bytes(), original)
            self.assertEqual((note.read_bytes(), draft.read_bytes()), (note_before, draft_before))
            note.write_text("The relay needs repairs.", encoding="utf-8")
            embed.side_effect = OSError("embedding provider is offline")
            with self.assertRaises(OSError):
                build_index(self.root, endpoint, "fixture", "embeddinggemma")
            self.assertEqual(target.read_bytes(), original)
        with mock.patch.object(V.http.client, "HTTPConnection") as connect:
            with self.assertRaises(ValueError):
                V._local_embeddings("http://192.0.2.10:8800", "fixture", ["private note"], timeout=.4)
            connect.assert_not_called()

    def test_stale_embedding_stays_out_until_the_exact_source_is_restored(self):
        rel = "wiki/Field Plan.md"
        old = "Authorize purchase of the cedar switch."
        new = "Postpone purchase of the cedar switch."
        note = self.put(rel, "")
        before = ("\ufeff---\r\nstatus: active\r\n---\r\n\r\n" + old + "\r\n").encode("utf-8")
        note.write_bytes(before)
        self.put(V._SEMANTIC_INDEX_FILE, json.dumps({
            "source_sha256": {rel: sha256(before).hexdigest()},
            "notes": {rel: {"title": "Cached title", "vec": [1.0, 0.0]}},
        }))
        query = "approval for equipment"
        with mock.patch.object(V, "_embed_query", return_value=[1.0, 0.0]):
            first, = V.search(query, semantic=True)
            self.assertEqual(first["title"], note.stem)
            result = V.replace_text(rel, old, new, expected_rev=V.read_note(rel)["rev"])
            self.assertEqual(result.get("updated"), rel)
            self.assertTrue(result.get("undo_operation"))
            self.assertEqual(V.search(query, semantic=True), [])
            updated, = V.search("postpone purchase", semantic=True)
            self.assertIn(new, updated["snippet"])
            refusal = V.replace_text(rel, new, old, expected_rev="stale")
            self.assertIn("stale revision", refusal["error"])
            with mock.patch.dict(sys.modules, {"vault_ops": V}):
                restored = V._write_history.rollback(self.root, result["undo_operation"], True)
            self.assertTrue(restored["applied"])
            self.assertEqual(note.read_bytes(), before)
            self.assertEqual(V.search(query, semantic=True), [first])

    def test_search_verifies_same_size_in_place_edits_before_returning_hits(self):
        rel = "wiki/Field Log.md"
        note = self.put(rel, "Old route is Norway.")
        before = note.stat()
        self.put(V._SEMANTIC_INDEX_FILE, json.dumps({
            "source_sha256": {rel: sha256(note.read_bytes()).hexdigest()},
            "notes": {rel: {"vec": [1.0, 0.0]}},
        }))
        with mock.patch.object(V, "_embed_query", return_value=[1.0, 0.0]):
            self.assertTrue(V.search("travel itinerary", semantic=True))
            note.write_bytes(b"New route is Turkey.")
            os.utime(note, ns=(before.st_atime_ns, before.st_mtime_ns))
            self.assertEqual(note.stat().st_size, before.st_size)
            self.assertEqual(note.stat().st_ino, before.st_ino)
            self.assertEqual(note.stat().st_mtime_ns, before.st_mtime_ns)
            self.assertEqual(V.search("travel itinerary", semantic=True), [])
            self.assertEqual(V.search("Norway", semantic=False), [])
            self.assertIn("Turkey", V.search("Turkey", semantic=False)[0]["snippet"])

    def test_body_examples_and_ambiguous_links_do_not_supersede_notes(self):
        first = "wiki/alpha/Plan.md"
        second = "wiki/beta/Plan.md"
        replacement = "wiki/Next Plan.md"
        self.put(first, "Routing change.\n\n```yaml\nstatus: superseded\nsupersedes: '[[Next Plan]]'\n```")
        self.put(second, "Alternative routing change.")
        self.put(replacement, "---\nsupersedes: '[[Plan]]'\n---\nA new routing change.")
        rows = {row["path"]: row for row in V.search("routing change", semantic=False)}
        self.assertNotIn("status", rows[first])
        self.assertTrue(all("superseded_by" not in row for row in rows.values()))
        self.put(replacement, "---\nsupersedes: '[[wiki/alpha/Plan]]'\n---\nA new routing change.")
        rows = {row["path"]: row for row in V.search("routing change", semantic=False)}
        self.assertEqual(rows[first]["superseded_by"], replacement)
        self.assertNotIn("superseded_by", rows[second])
        self.assertNotIn("superseded_by", rows[replacement])
        self.put(replacement, "---\nstatus: pending-review\nsupersedes: '[[wiki/alpha/Plan]]'\n---\nA suggested routing change.")
        rows = {row["path"]: row for row in V.search("routing change", semantic=False)}
        self.assertNotIn("superseded_by", rows[first])
        self.assertEqual(rows[replacement]["status"], "pending-review")

    def test_long_search_keeps_the_strongest_matches_and_adds_other_evidence(self):
        semantic_paths = [f"wiki/Hardware {i}.md" for i in range(10)]
        lexical_paths = [f"wiki/Cobalt relay {i}.md" for i in range(4)]
        for path in semantic_paths:
            self.put(path, "A switch used on a remote circuit.")
        for path in lexical_paths:
            self.put(path, "Cobalt relay installed by the workshop.")
        self.put(V._SEMANTIC_INDEX_FILE, json.dumps({
            "notes": {path: {"vec": [1.0, i / 10]} for i, path in enumerate(semantic_paths)},
        }))
        with mock.patch.object(V, "_embed_query", return_value=[1.0, 0.0]):
            for mode in (False, True):
                with self.subTest(evidence=mode):
                    short = V.search("cobalt relay", limit=5, semantic=True, evidence=mode)
                    long = V.search("cobalt relay", limit=10, semantic=True, evidence=mode)
                    self.assertEqual(long[:5], short)
                    self.assertEqual(len({row["path"] for row in long}), 10)
                    self.assertTrue(any(row["path"] in lexical_paths for row in long[:5]))
                    self.assertTrue(any(row["path"] in semantic_paths for row in long[5:]))

    def test_additional_results_keep_relevance_and_reward_terms_in_the_same_passage(self):
        head = [f"wiki/Primary {i}.md" for i in range(V._RELEVANCE_HEAD)]
        spread = "wiki/Scattered topics.md"
        related = "wiki/Workshop appendix.md"
        direct = "wiki/Routing decision.md"
        for path in head:
            self.put(path, "Primary workshop background.")
        filler = "General workshop notes. " * 60
        self.put(spread, "Validator.\n\n" + filler + "Transport.\n\n" + filler + "Certificate.")
        self.put(related, "Workshop details for the certificate appendix.")
        self.put(direct, "The validator checks the transport certificate.")
        entries = {note.relative: V._scan_entry(note, self.root) for note in V._scan_notes(self.root)}
        paths = [*head, spread, related, direct]
        rank = {path: i for i, path in enumerate(paths)}
        ranked = V._passage_tail([{"path": path} for path in paths], rank, rank, entries,
                                 ["validator", "transport", "certificate"])
        self.assertEqual([row["path"] for row in ranked], [*head, spread, direct, related])

    def test_passage_scan_preserves_word_boundaries_and_unicode_matching(self):
        path = "wiki/Calibration.md"
        texts = (
            "Transport transport_certificate. atransport prevalidator. validator transport. End.",
            "Café: transport, validator. Transport². Çekim hazırlıkları.",
            "Transport and ſealing. Valves are isolated. The valve is tested.",
            "Transport. " + ("storage " * 80) + "Certificate and validator.",
            "知識 管理。知識。台北連接。User: close valve.",
        )
        for text in texts:
            self.put(path, text)
            entry = next(V._scan_entry(item, self.root) for item in V._scan_notes(self.root)
                         if item.relative == path)
            for terms in (("transport", "validator", "certificate"), ("sealing", "valve"), ("知識", "管理", "valve")):
                pattern = V._passage_pattern(terms)
                for size in (22, 240):
                    with self.subTest(text=text[:30], terms=terms, size=size):
                        with mock.patch.object(V, "_literal_passage_pattern", return_value=None):
                            expected = V._supported_terms(entry, terms, pattern, size)
                        self.assertEqual(V._supported_terms(entry, terms, pattern, size), expected)

    def test_hybrid_head_rewards_local_support_without_changing_the_candidate_set(self):
        matching = "wiki/Workbench decision.md"
        adjacent = [f"wiki/Background {i}.md" for i in range(9)]
        self.put(matching, "Calibrate the torque wrench against the ceramic gauge.")
        for path in adjacent:
            self.put(path, "General workshop equipment and a separate torque check.")
        self.put(V._SEMANTIC_INDEX_FILE, json.dumps({
            "notes": {path: {"vec": [1.0, i / 8]} for i, path in enumerate(
                adjacent[:4] + [matching] + adjacent[4:])},
        }))
        query = "calibrate torque ceramic gauge"
        with mock.patch.object(V, "_embed_query", return_value=[1.0, 0.0]) as embed:
            for mode in (False, True):
                with self.subTest(evidence=mode):
                    with mock.patch.object(V, "_rank_supported_results", side_effect=lambda pairs, *_: pairs):
                        original = V.search(query, semantic=True, evidence=mode)
                    embed.reset_mock()
                    ranked = V.search(query, semantic=True, evidence=mode)
                    embed.assert_called_once()
                    self.assertEqual(ranked[0]["path"], matching)
                    self.assertEqual({row["path"] for row in ranked}, {row["path"] for row in original})
                    self.assertEqual(ranked[-1], original[-1])
                    self.assertEqual(V.search(query, limit=5, semantic=True, evidence=mode), ranked[:5])

    def test_hybrid_head_requires_corroboration_to_replace_an_existing_first_page_match(self):
        leaders = [f"wiki/Workshop {n}.md" for n in range(5)]
        distraction = "wiki/Terminology.md"
        decision = "wiki/Routing decision.md"
        for path in leaders:
            self.put(path, "Workshop reference notes.")
        self.put(distraction, "A validator. The validator rules. Validator documentation.")
        self.put(decision, "Use the validator to check the transport certificate.")
        sources = {note.relative: V._scan_entry(note, self.root) for note in V._scan_notes(self.root)}
        paths = leaders + [distraction, decision]
        verified = [({"path": path}, sources[path]) for path in paths]
        lexical = {distraction: 0, decision: 1}
        semantic = {path: rank for rank, path in enumerate(leaders + [decision])}
        terms = ["validator", "transport", "certificate"]
        for ranking, allowed in (({distraction: 0}, False), (lexical, True)):
            with self.subTest(supported=allowed):
                result = V._rank_supported_results(verified, (ranking, semantic), sources, terms)
                output = [row["path"] for row, _ in result]
                self.assertEqual(set(output), set(paths))
                self.assertNotIn(distraction, output[:5])
                self.assertTrue(set(leaders[:4]) <= set(output[:5]))
                self.assertEqual(decision in output[:5], allowed)

    def test_hybrid_head_keeps_context_when_the_two_leading_sources_agree(self):
        paths = ["wiki/Calibration.md", "wiki/Procedure.md"] + [f"wiki/Other {n}.md" for n in range(8)]
        self.put(paths[0], "Calibrate the torque wrench against the ceramic gauge. Calibrate the torque wrench.")
        self.put(paths[1], "Calibrate the ceramic gauge before the torque test.")
        for path in paths[2:]:
            self.put(path, "Check tool storage before the torque test.")
        self.put(V._SEMANTIC_INDEX_FILE, json.dumps({
            "notes": {path: {"vec": [1.0, i / 8]} for i, path in enumerate(paths)},
        }))
        with mock.patch.object(V, "_embed_query", return_value=[1.0, 0.0]), mock.patch.object(
                V, "_rank_supported_results", wraps=V._rank_supported_results) as rerank:
            paths_returned = [row["path"] for row in V.search("calibrate torque ceramic gauge", semantic=True)]
        self.assertEqual(paths_returned[:2], paths[:2])
        rerank.assert_not_called()

    def test_semantic_index_never_reuses_an_old_snapshot_for_a_broken_refresh(self):
        path = self.put(V._SEMANTIC_INDEX_FILE, json.dumps({"notes": {"one.md": {"vec": [1.0, 0.0]}}}))
        self.assertIn("one.md", V._load_index_cached(path)["notes"])
        old_key = V._index_key(path)

        path.write_text("{invalid", encoding="utf-8")
        for _ in range(2):
            with self.assertRaises(json.JSONDecodeError):
                V._load_index_cached(path)

        path.write_text(json.dumps({"notes": {"two.md": {"vec": [0.0, 1.0]}}}), encoding="utf-8")
        # Simulate restoration reusing the old size, identity and timestamp.
        with mock.patch.object(V, "_index_key", return_value=old_key):
            self.assertEqual(list(V._load_index_cached(path)["notes"]), ["two.md"])

    def test_semantic_index_refreshes_an_atomic_replacement_with_same_mtime_and_size(self):
        old = self.put(V._SEMANTIC_INDEX_FILE, json.dumps({"notes": {"one.md": {"vec": [1.0, 0.0]}}}))
        self.assertIn("one.md", V._load_index_cached(old)["notes"])
        identity = old.stat()
        new = self.put("replacement.json", json.dumps({"notes": {"two.md": {"vec": [0.0, 1.0]}}}))
        os.utime(new, ns=(identity.st_atime_ns, identity.st_mtime_ns))
        os.replace(new, old)
        self.assertEqual(old.stat().st_mtime_ns, identity.st_mtime_ns)
        self.assertEqual(old.stat().st_size, identity.st_size)
        self.assertEqual(list(V._load_index_cached(old)["notes"]), ["two.md"])

    def test_semantic_index_refresh_started_before_replacement_is_not_cached(self):
        target = self.put(V._SEMANTIC_INDEX_FILE, json.dumps({"notes": {"old.md": {"vec": [1.0, 0.0]}}}))
        replacement = self.put("replacement.json", json.dumps({"notes": {"new.md": {"vec": [0.0, 1.0]}}}))
        read_text = Path.read_text

        def read_then_replace(path, **kwargs):
            text = read_text(path, **kwargs)
            if path == target:
                os.replace(replacement, target)
            return text

        with mock.patch.object(Path, "read_text", read_then_replace):
            with self.assertRaisesRegex(OSError, "semantic index changed"):
                V._load_index_cached(target)
        self.assertEqual(list(V._load_index_cached(target)["notes"]), ["new.md"])

    def test_semantic_index_keeps_the_newer_refresh_when_identities_repeat(self):
        path = self.put(V._SEMANTIC_INDEX_FILE, json.dumps({"notes": {"old.md": {"vec": [1.0, 0.0]}}}))
        original_key, newer_key = ("original",), ("newer",)
        original_read = Path.read_text
        inner_snapshot = None

        def interleaved_read(source, **kwargs):
            nonlocal inner_snapshot
            old_text = original_read(source, **kwargs)
            if inner_snapshot is None and "old.md" in old_text:
                source.write_text(json.dumps({"notes": {"new.md": {"vec": [0.0, 1.0]}}}), encoding="utf-8")
                inner_snapshot = V._load_index_cached(source)
            return old_text

        with mock.patch.object(V, "_index_key", side_effect=(original_key, newer_key, newer_key, original_key)), \
                mock.patch.object(Path, "read_text", interleaved_read):
            with self.assertRaisesRegex(OSError, "a newer semantic index refresh"):
                V._load_index_cached(path)
        with mock.patch.object(V, "_index_key", return_value=newer_key):
            self.assertIs(V._load_index_cached(path), inner_snapshot)
            self.assertEqual(list(inner_snapshot["notes"]), ["new.md"])

    def test_duplicate_guard_blocks_a_renamed_copy_and_allows_same_title_new_content(self):
        def note(title, decision):
            return f"# {title}\n\n## For future agent\n\nProcess checklist.\n\n## Detail\n\n{decision}\n"

        first = self.put("wiki/operations/Checklist.md", note("Checklist", "Leave the dispatch ledger at reception."))
        original = first.read_bytes()
        copy = V.save_note("Opening procedure", note("Opening procedure", "Leave the dispatch ledger at reception."),
                           path="wiki/Opening procedure.md")
        self.assertTrue(copy["blocked"])
        self.assertFalse((self.root / "wiki/Opening procedure.md").exists())
        other = V.save_note("Checklist", note("Checklist", "Charge the beacon in the workshop."),
                            path="wiki/workshop/Checklist.md")
        self.assertEqual(other["saved"], "wiki/workshop/Checklist.md")
        self.assertTrue(other["duplicate_candidates"][0]["alias_match"])
        self.assertEqual(first.read_bytes(), original)

    def test_duplicate_guard_preserves_scope_and_content_beyond_the_overlap_sample(self):
        summary = "Use the checks approved for the current shift."
        shared = "Inspect the report and note the result before closing. " * 28
        body = f"## For future agent\n{summary}\n\n## Check\n\n{shared}"
        original = V.save_note("Shift report TK-211", body + "Reset to 30 minutes.",
                               path="wiki/shift-a.md", set_fields={"location": "west"})
        self.assertEqual(original["saved"], "wiki/shift-a.md")
        for path, title, details, location in (
            ("scope", "Shift report TK-211", "Reset to 30 minutes.", "east"),
            ("reference", "Shift report FT-211", "Reset to 30 minutes.", "west"),
            ("late-detail", "Shift report TK-211", "Reset to 50 minutes.", "west"),
        ):
            with self.subTest(path=path):
                result = V.save_note(title, body + details, path=f"wiki/{path}.md", set_fields={"location": location})
                self.assertEqual(result.get("saved"), f"wiki/{path}.md", result)
        repeated = V.save_note("Shift report TK-211", body + "Reset to 30 minutes.",
                               path="wiki/repeat.md", set_fields={"location": "west"})
        self.assertTrue(repeated["blocked"])

    def test_duplicate_guard_requires_readable_markdown_and_leaves_code_intact(self):
        body = "## For future agent\nReview this shell example.\n\n~~~sh\n\n# Instructions\n\n~~~\n"
        changed = body.replace("# Instructions", "# Instructions for the editor")
        self.assertNotEqual(V._duplicate_content(body, "Instructions"), V._duplicate_content(changed, "Instructions"))
        unreadable = self.put("wiki/corrupt.md", "")
        unreadable.write_bytes(b"\xff")
        result = V.save_note("Prepared fixture", "Confirm the desk is clear.", path="wiki/practical.md")
        self.assertTrue(result["blocked"])
        self.assertIn("scan_error", result)
        self.assertFalse((self.root / "wiki/practical.md").exists())

    def test_post_write_argv_preserves_literal_arguments(self):
        destination = self.root / "hook evidence.json"
        program = "import json, pathlib, sys; pathlib.Path(sys.argv[1]).write_text(json.dumps(sys.argv[2:]))"
        argv = [sys.executable, "-B", "-c", program, str(destination), "literal $HOME's value"]
        with mock.patch.dict(os.environ, {"OBSIDIAN_POST_WRITE_ARGV": json.dumps(argv),
                                           "OBSIDIAN_POST_WRITE_CMD": "unused-hook"}):
            result = V._run_post_write(self.root, "Inbox/example note.md", "SAVE")
        self.assertTrue(result["ok"], result)
        self.assertEqual(json.loads(destination.read_text()),
                         ["literal $HOME's value", str(self.root), "Inbox/example note.md", "SAVE"])

        with mock.patch.dict(os.environ, {"OBSIDIAN_POST_WRITE_ARGV": "[null]"}):
            self.assertFalse(V._run_post_write(self.root, "Inbox/example note.md", "SAVE")["ran"])

    def test_move_partial_readback_failure(self):
        self.put("wiki/old.md", "source")
        self.put("wiki/ref.md", "[[wiki/old]]")
        with mock.patch.object(V, "_write_atomic", return_value=False):
            result = V.move_note("wiki/old.md", "wiki/new.md")
        self.assertTrue(result["source_removed"])
        self.assertTrue(result["partial"])
        self.assertEqual(result["failed_links"], ["wiki/ref.md"])
        self.assertEqual(result["links_updated"], [])
        self.assertIn("error", result)
        self.assertNotIn("warning", result)
        self.assertTrue((self.root / "wiki/new.md").exists())

    def test_move_exception_preserves_completed_links(self):
        self.put("wiki/old.md", "source")
        self.put("wiki/a.md", "[[wiki/old]]")
        self.put("wiki/b.md", "[[wiki/old]]")
        original = V._write_atomic

        def fail_second(path, text):
            if path.name == "b.md":
                raise RuntimeError("injected interruption")
            return original(path, text)

        with mock.patch.object(V, "_write_atomic", side_effect=fail_second):
            result = V.move_note("wiki/old.md", "wiki/new.md")
        self.assertEqual(result["links_updated"], [{"path": "wiki/a.md", "links": 1}])
        self.assertEqual(result["failed_links"], ["wiki/b.md"])
        self.assertFalse(result["link_scan_complete"])
        self.assertTrue(result["source_removed"])
        self.assertIn("injected interruption", result["link_repair_error"])
        self.assertNotIn("warning", result)

    def test_move_source_removal_failure_is_partial(self):
        src = self.put("wiki/old.md", "source")
        unlink = Path.unlink

        def fail_source(path, *args, **kwargs):
            if path == src:
                raise PermissionError("locked source")
            return unlink(path, *args, **kwargs)

        with mock.patch.object(Path, "unlink", fail_source):
            result = V.move_note("wiki/old.md", "wiki/new.md")
        self.assertFalse(result["source_removed"])
        self.assertTrue(result["destination_created"])
        self.assertTrue(result["partial"])
        self.assertEqual(result["links_updated"], [])
        self.assertTrue(src.exists())
        self.assertEqual(src.read_bytes(), (self.root / "wiki/new.md").read_bytes())

    def test_read_cap_and_update_replace_refuse_without_mutation(self):
        path = self.put("wiki/huge.md", "unique-anchor\n" + "x" * 4_000_000)
        original = path.read_bytes()
        read = V.read_note("wiki/huge.md")
        self.assertTrue(read["read_truncated"])
        self.assertTrue(read["truncated"])
        self.assertFalse(read["write_allowed"])
        self.assertIsNone(read["rev"])
        self.assertEqual(read["total_chars"], len(path.read_text(encoding="utf-8")))
        with mock.patch.object(V, "_write_atomic") as write:
            update = V.update_note("wiki/huge.md", append="extra")
            replace = V.replace_text("wiki/huge.md", "unique-anchor", "replacement")
        for result in (update, replace):
            self.assertTrue(result["read_truncated"])
            self.assertFalse(result["written"])
        write.assert_not_called()
        self.assertEqual(path.read_bytes(), original)

    def test_exact_read_cap_and_tail_growth_guard(self):
        path = self.put("wiki/cap.md", "x" * 4_000_000)
        text = V._read_safe(path)
        self.assertFalse(text.read_truncated)
        self.assertTrue(V.read_note("wiki/cap.md")["rev"])
        self.put("wiki/cap.md", str(text) + "unseen tail")
        self.assertFalse(V._unchanged_since(path, text))

    def test_index_false_is_bookkeeping_failure(self):
        self.put("index.md", "## wiki/concepts/\n\n")
        with mock.patch.object(V, "_write_atomic", return_value=False):
            with self.assertRaisesRegex(OSError, "read-back mismatch"):
                V._add_index_entry(self.root, "wiki/concepts/a.md", "summary")
        self.bk.stop()
        self.put("wiki/concepts/a.md", "body")
        with mock.patch.object(V, "_write_atomic", return_value=False):
            result = V._bookkeep(self.root, "save", "wiki/concepts/a.md", "test", summary="summary")
        self.assertTrue(result["written"])
        self.assertIn("index", str(result["bookkeeping_error"]))
        self.assertNotIn("entry added", str(result))



    def test_114_indirect_paths_reject_junctions_and_non_notes(self):
        import subprocess
        outside = TemporaryDirectory(prefix="obsidian-outside-")
        self.addCleanup(outside.cleanup)
        out = Path(outside.name)
        sentinel = out / "foreign.md"
        sentinel.write_text("[[wiki/old]]", encoding="utf-8")
        for name in ("Inbox", "Logs", "linked"):
            link = self.root / name
            if os.name == "nt":
                result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(out)], capture_output=True)
                self.assertEqual(result.returncode, 0)
            else:
                link.symlink_to(out, target_is_directory=True)
        self.assertIn("error", V.save_note("capture", "unique content", allow_duplicate=True))
        with self.assertRaises(OSError):
            V._append_log_line(self.root, "test", "line")
        self.assertIsNone(V._resolve_in_vault(self.root, "settings.json"))
        self.assertIsNone(V._resolve_in_vault(self.root, "note.md:stream.md"))
        self.assertFalse(any(p.name == "foreign.md" for p in V._iter_notes(self.root)))
        self.assertFalse(V.search("foreign", semantic=False))
        self.assertFalse(any(note.path.name == "foreign.md" for note in V._scan_notes(self.root, strict=True)))
        V._rewrite_links_for_move(self.root, "wiki/old.md", "wiki/new.md")
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "[[wiki/old]]")
        self.assertEqual([p.name for p in out.iterdir()], ["foreign.md"])

    def test_114_readback_failure_never_reports_success_or_fresh_rev(self):
        self.put("Inbox/a.md", "original")
        calls = [lambda: V.save_note("new", "unique content", path="Inbox/new.md", allow_duplicate=True),
                 lambda: V.update_note("Inbox/a.md", append="addition"),
                 lambda: V.replace_text("Inbox/a.md", "original", "replacement")]
        with mock.patch.object(V, "_write_atomic", return_value=False):
            for call in calls:
                result = call()
                self.assertIn("error", result)
                self.assertIsNone(result.get("rev"))
                self.assertIs(result.get("verified"), False)
                self.assertNotIn("saved", result)
                self.assertNotIn("updated", result)
        self.bk.target._bookkeep.assert_not_called()

    def test_114_invalid_utf8_never_gets_rewritten(self):
        p = self.put("Inbox/bad.md", "placeholder")
        data = b"original\xff\n"
        p.write_bytes(data)
        self.assertIn("error", V.update_note("Inbox/bad.md", append="new"))
        self.assertIn("error", V.replace_text("Inbox/bad.md", "original", "new"))
        self.assertNotIn("rev", V.read_note("Inbox/bad.md"))
        self.assertEqual(p.read_bytes(), data)

    def test_114_create_does_not_overwrite_late_competing_file(self):
        p = self.root / "Inbox/new.md"
        def competitor(*args):
            p.write_text("other writer", encoding="utf-8")
            return {}
        with mock.patch.object(V, "_duplicate_gate", side_effect=competitor):
            result = V.save_note("new", "unique content", path="Inbox/new.md")
        self.assertIn("error", result)
        self.assertEqual(p.read_text(encoding="utf-8"), "other writer")

    def test_114_move_revision_checks_copied_bytes_and_link_edits(self):
        p = self.put("wiki/old.md", "source")
        real_read = V._read_safe
        def changed_after_revision(path, **kwargs):
            value = real_read(path, **kwargs)
            if path == p:
                p.write_text("concurrent edit", encoding="utf-8")
            return value
        with mock.patch.object(V, "_read_safe", side_effect=changed_after_revision):
            result = V.move_note("wiki/old.md", "wiki/new.md", expected_rev=V._text_rev("source"))
        self.assertIn("error", result)
        self.assertTrue(p.exists())
        self.assertFalse((self.root / "wiki/new.md").exists())
        ref = self.put("wiki/ref.md", "[[wiki/old]]")
        original_split = V._MOVE_CODE_RE.split
        def concurrent_split(text):
            if text == "[[wiki/old]]":
                ref.write_text("concurrent edit", encoding="utf-8")
            return original_split(text)
        with mock.patch.object(V, "_MOVE_CODE_RE") as pattern:
            pattern.split.side_effect = concurrent_split
            _, failed = V._rewrite_links_for_move(self.root, "wiki/old.md", "wiki/new.md")
        self.assertIn("wiki/ref.md", failed)
        self.assertEqual(ref.read_text(encoding="utf-8"), "concurrent edit")

    def test_wikilinks_distinguish_qualified_relative_alias_and_ambiguous_targets(self):
        template = "---\ntype: project\ndate: 2026-06-18\ntags: [project]\nai-first: true\n"
        self.put("wiki/Projects/River.md", template + 'aliases: ["River Control"]\n---\n')
        self.put("wiki/Decisions/River.md", template + "---\n")
        self.put("wiki/Projects/Relative.md", "[[./River.md#Summary]]\n")
        self.put("wiki/Guide.md", "[[Projects/River#Summary|Calibration]]\n[[River Control]]\n`[[Decisions/River]]`\n")
        self.put("wiki/Undecided.md", "[[River]]\n")
        self.put("wiki/Draft.md", template + "---\n## For future agent\nCalibration context.\n"
                 "[[Decisions/River]]\n[[Different/River]]\n[[River]]\n")
        self.assertEqual({Path(name).as_posix() for name in V.backlinks("wiki/Projects/River.md")["backlinks"]},
                         {"wiki/Guide.md", "wiki/Projects/Relative.md"})
        self.assertEqual(V.backlinks("wiki/Decisions/River")["count"], 1)
        self.assertTrue(V.backlinks("River")["ambiguous"])
        report = V.validate_note("wiki/Draft.md")
        self.assertEqual(report["ambiguous_links"], ["River"])
        self.assertEqual([line for line in report["issues"] if "wikilink" in line],
                         ["unresolved wikilink: [[Different/River]]"])
        self.assertEqual(V.vault_health()["ambiguous_links"]["count"], 2)
        self.assertEqual(V.vault_health()["wanted_notes"]["count"], 1)

    def test_move_preserves_relative_targets_and_does_not_retarget_ambiguous_links(self):
        old_note = "[[./Calibration#Date|reference]]\n[[../../Root#Title]]\n"
        self.put("wiki/Projects/River.md", old_note)
        self.put("wiki/Projects/Calibration.md", "Retain this target.")
        self.put("Root.md", "Root target.")
        self.put("wiki/Decisions/River.md", "Another River.")
        self.put("wiki/Guide.md", "[[Projects/River#Summary|Calibration]]\n[[Decisions/River]]\n[[River]]\n`[[Projects/River]]`\n")
        moved = V.move_note("wiki/Projects/River.md", "wiki/Archive/Control.md", expected_rev=V._text_rev(old_note))
        self.assertNotIn("error", moved)
        self.assertTrue(moved["source_removed"])
        self.assertEqual((self.root / "wiki/Archive/Control.md").read_text(encoding="utf-8"),
                         "[[wiki/Projects/Calibration#Date|reference]]\n[[../../Root#Title]]\n")
        self.assertEqual((self.root / "wiki/Guide.md").read_text(encoding="utf-8"),
                         "[[wiki/Archive/Control#Summary|Calibration]]\n[[Decisions/River]]\n[[River]]\n`[[Projects/River]]`\n")

    def test_114_log_write_requires_readback(self):
        (self.root / "Logs").mkdir()
        with mock.patch.object(V, "_write_atomic", return_value=False):
            with self.assertRaisesRegex(OSError, "read-back"):
                V._append_log_line(self.root, "test", "effect")



    def test_114_metadata_preserves_yaml_text_and_escaped_aliases(self):
        import yaml
        alias = r"C:\new\target"
        result = V.save_note("Metadata", "Unique metadata fixture", path="Inbox/meta.md",
                             aliases=[alias], set_fields={"description": "A # B"})
        self.assertNotIn("error", result)
        text = (self.root / "Inbox/meta.md").read_text(encoding="utf-8")
        fm = yaml.safe_load("\n".join(V._split_frontmatter(text)[0]))
        self.assertEqual(fm["description"], "A # B")
        self.assertEqual(fm["aliases"], [alias])
        self.assertEqual(V._frontmatter_aliases(text), [alias])
        update = V.update_note("Inbox/meta.md", set_fields={"description": "C # D"}, aliases=['quoted "term"'])
        self.assertNotIn("error", update)
        text = (self.root / "Inbox/meta.md").read_text(encoding="utf-8")
        fm = yaml.safe_load("\n".join(V._split_frontmatter(text)[0]))
        self.assertEqual(fm["description"], "C # D")
        self.assertEqual(fm["aliases"], [alias, 'quoted "term'])
        bad = V.update_note("Inbox/meta.md", set_fields={"description\nsource": "bad"})
        self.assertIn("error", bad)
        self.assertEqual((self.root / "Inbox/meta.md").read_text(encoding="utf-8"), text)

    def test_114_validator_rejects_truncated_and_malformed_sources(self):
        text = "---\ntype: note\ndate: 2026-01-01\ntags: [fixture]\nai-first: true\nbroken: [\n---\n\n## For future agent\n\nSummary.\n"
        self.put("wiki/invalid.md", text)
        self.assertFalse(V.validate_note("wiki/invalid.md")["ok"])
        self.put("wiki/large.md", "x" * 4_000_001)
        result = V.validate_note("wiki/large.md")
        self.assertTrue(result.get("read_truncated"))
        self.assertFalse(result["ok"])

    def test_inbox_name_readable_no_double_date_and_word_boundary(self):
        today = "2026-12-23"
        cases = (
            (f"Voice STT: local model -> cloud engine ({today})", "Voice STT local model cloud engine"),
            (f"Voice STT rolled out to all profiles ({today})", "Voice STT rolled out to all profiles"),
            (f"{today} - Türkçe başlık denemesi", "Türkçe başlık denemesi"),
            (today, "untitled"),
            ("bad#link[1]/../escape: test?", "bad link 1 .. escape test"),
            ("2026-11-15 tarihli geçmiş toplantı notu", "2026-11-15 tarihli geçmiş toplantı notu"),
            ("   spaced   title   with   tabs\t ", "spaced title with tabs"),
        )
        for title, expected in cases:
            with self.subTest(title=title):
                self.assertEqual(V._inbox_name(title, today), expected)
        long_title = "İstanbul dağıtım planında kullanıcı tek uygulama içinde ayarlardan Türkçe veya İngilizce seçebilmeli"
        truncated = V._inbox_name(long_title, today, limit=72)
        self.assertLessEqual(len(truncated), 72)
        self.assertEqual(truncated, "İstanbul dağıtım planında kullanıcı tek uygulama içinde ayarlardan")

    def test_save_note_and_capture_idea_use_readable_inbox_filenames(self):
        from datetime import datetime
        today = datetime.now().strftime("%Y-%m-%d")
        saved = V.save_note(f"Audio STT rollout ({today})", "All profiles switched to cloud transcription.")
        self.assertEqual(saved.get("saved"), f"Inbox/{today} - Audio STT rollout.md", saved)
        self.assertTrue(V.validate_note(saved["saved"])["ok"])
        self.assertTrue((self.root / saved["saved"]).is_file())
        duplicate = V.save_note(f"Audio STT rollout ({today})", "Second write with same title on same day.")
        self.assertIn("error", duplicate)
        idea = V.capture_idea("Short readable idea capture for inbox")
        self.assertEqual(idea.get("saved"), f"Inbox/{today} - Short readable idea capture for inbox.md", idea)
        self.assertTrue(V.validate_note(idea["saved"])["ok"])


class MaintenanceP1(unittest.TestCase):
    NOW = 1_800_000_000.0

    def setUp(self):
        self.tmp = TemporaryDirectory(prefix="obsidian-maint-p1-")
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        spec = importlib.util.spec_from_file_location("payload.scripts.session_dedupe_p1", DEDUPE)
        self.sd = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.sd)
        self.sd.STATE = self.root / "seen.json"
        self.sd.BAK = self.root / "seen.json.bak"
        self.sd.LOCK = self.root / "seen.lock"
        self.sd.DB = self.root / "state.db"
        with contextlib.closing(sqlite3.connect(self.sd.DB)) as con, con:
            con.executescript("""
                create table sessions(id text primary key, title text, source text,
                  message_count integer, started_at real, last_activity_at real, ended_at real);
                create table messages(id integer primary key, session_id text, role text,
                  timestamp real, content text);
            """)

    def session(self, sid, rows):
        with contextlib.closing(sqlite3.connect(self.sd.DB)) as con, con:
            con.execute("insert or ignore into sessions values (?,?,'cli',0,?,?,null)",
                        (sid, sid, self.NOW - 100, self.NOW - 50))
            for mid, role in rows:
                con.execute("insert into messages values (?,?,?,?,?)",
                            (mid, sid, role, self.NOW - 60 + mid, f"full {role} text {mid}"))

    def call(self, fun, *args, **kwargs):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(fun(*args, **kwargs), 0)
        return json.loads(buf.getvalue())

    def candidates(self, limit=500, now=None):
        with mock.patch.object(self.sd.time, "time", return_value=now or self.NOW):
            return self.call(self.sd.candidates, "2020-01-01", 0, limit, False, 14)

    def work(self):
        return self.sd._load_work()

    def test_boundary_includes_final_assistant_and_stays_fixed(self):
        self.session("a", [(1, "user"), (2, "assistant")])
        candidate = self.candidates()["sessions"][0]
        self.assertEqual(candidate["seen_upto"]["id"], 2)
        self.assertEqual(candidate["new_user_messages"], 1)
        self.assertEqual(candidate["new_assistant_messages"], 1)
        self.session("a", [(3, "user")])
        reply = self.call(self.sd.messages, "a", "assistant", 0, 40, 2)
        self.assertEqual(reply["messages"][0]["content"], "full assistant text 2")
        self.assertTrue(reply["exhausted"])
        self.assertEqual(self.candidates()["sessions"][0]["seen_upto"]["id"], 2)
        self.call(self.sd.mark, ["a"], "done", 2)
        self.assertEqual(self.candidates()["sessions"][0]["seen_upto"]["id"], 3)

    def test_late_assistant_is_reply_only_candidate(self):
        self.session("a", [(1, "user")])
        self.candidates()
        self.call(self.sd.mark, ["a"], "done", 1)
        self.session("a", [(2, "assistant")])
        rec = self.candidates()["sessions"][0]
        self.assertTrue(rec["reply_only"])
        self.assertEqual(rec["new_user_messages"], 0)
        self.assertEqual(rec["seen_from"]["id"], 1)
        self.assertEqual(rec["seen_upto"]["id"], 2)

    def test_overflow_queue_survives_fourteen_days(self):
        self.session("a", [(1, "user"), (2, "assistant")])
        self.session("b", [(3, "user"), (4, "assistant")])
        first = self.candidates(limit=1)
        self.assertEqual(first["deferred_count"], 1)
        self.assertEqual(first["pending_count"], 2)
        oid = self.work()["pending"]["b"]["operation_id"]
        self.call(self.sd.mark, ["a"], "done", 2)
        # A fresh module/process reads the same persistent file, beyond the horizon.
        later = self.candidates(limit=1, now=self.NOW + 15 * 86400)
        self.assertEqual(later["ids"], ["b"])
        self.assertEqual(later["sessions"][0]["operation_id"], oid)
        self.call(self.sd.mark, ["b"], "done", 4)
        self.assertFalse(self.work()["pending"])

    def test_partial_mark_preserves_remaining_queued_reply(self):
        self.session("a", [(1, "user"), (2, "assistant")])
        oid = self.candidates()["sessions"][0]["operation_id"]
        self.call(self.sd.mark, ["a"], "partial", 1)
        rec = self.candidates(now=self.NOW + 15 * 86400)["sessions"][0]
        self.assertEqual(rec["operation_id"], oid)
        self.assertTrue(rec["reply_only"])
        self.assertEqual(next(iter(self.work()["marks"].values()))["phase"], "committed")

    def start(self):
        self.session("a", [(1, "user"), (2, "assistant")])
        oid = self.candidates()["sessions"][0]["operation_id"]
        out = self.call(self.sd.operation, oid, "stable-step", "begin", "wiki/a.md", "append fact")
        self.assertEqual(out["action"], "WRITE")
        return oid

    def test_journal_replay_and_unverified_mark_guard(self):
        oid = self.start()
        again = self.call(self.sd.operation, oid, "stable-step", "begin", "wiki/a.md", "append fact")
        self.assertEqual(again["action"], "RECONCILE")
        with self.assertRaisesRegex(self.sd.StateError, "unverified"):
            self.call(self.sd.mark, ["a"], "done", 2)
        with self.assertRaises(self.sd.StateError):
            self.sd.operation(oid, "stable-step", "begin", "wiki/other.md", "different effect")
        self.call(self.sd.operation, oid, "stable-step", "done")
        self.assertEqual(self.call(self.sd.operation, oid, "stable-step", "begin")["action"], "NOOP")
        self.call(self.sd.mark, ["a"], "done", 2)
        self.assertEqual(self.work()["operations"][oid]["phase"], "marked")

    def test_crash_before_watermark_keeps_verified_steps(self):
        oid = self.start()
        self.call(self.sd.operation, oid, "stable-step", "done")
        with mock.patch.object(self.sd, "_save", side_effect=self.sd.StateError("crash before mark")):
            with self.assertRaises(self.sd.StateError):
                self.sd.mark(["a"], "done", 2)
        self.assertEqual(self.work()["operations"][oid]["phase"], "mark_started")
        self.assertEqual(next(iter(self.work()["marks"].values()))["phase"], "started")
        rec = self.candidates()["sessions"][0]
        self.assertEqual(rec["operation_id"], oid)
        self.assertEqual(rec["operation_steps"]["stable-step"]["phase"], "verified")
        self.call(self.sd.mark, ["a"], "done", 2)
        self.assertEqual(self.work()["operations"][oid]["phase"], "marked")
        self.assertEqual(next(iter(self.work()["marks"].values()))["phase"], "committed")

    def test_crash_after_watermark_reconciles_without_replay(self):
        oid = self.start()
        self.call(self.sd.operation, oid, "stable-step", "done")
        original = self.sd._save_work
        calls = 0

        def crash_on_commit(work):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise self.sd.StateError("crash after mark")
            return original(work)

        with mock.patch.object(self.sd, "_save_work", side_effect=crash_on_commit):
            with self.assertRaises(self.sd.StateError):
                self.sd.mark(["a"], "done", 2)
        self.assertEqual(self.sd._load()["a"]["seen_upto"]["id"], 2)
        self.assertEqual(self.candidates()["count"], 0)
        self.assertEqual(self.work()["operations"][oid]["phase"], "marked")
        self.assertFalse(self.work()["pending"])

    def test_corrupt_queue_fails_closed(self):
        Path(str(self.sd.STATE) + ".work.json").write_text("{invalid", encoding="utf-8")
        with self.assertRaises(self.sd.StateError):
            self.candidates()



    def test_114_committed_journal_prevents_replay_after_state_recovery(self):
        oid = self.start()
        self.call(self.sd.operation, oid, "stable-step", "done")
        self.call(self.sd.mark, ["a"], "done", 2)
        self.sd.BAK.write_text("{}", encoding="utf-8")
        self.sd.STATE.write_text("{broken", encoding="utf-8")
        self.assertEqual(self.sd._load()["a"]["seen_upto"]["id"], 2)
        self.assertEqual(self.candidates()["count"], 0)
        self.sd.STATE.unlink()
        self.sd.BAK.unlink()
        self.assertEqual(self.sd._load()["a"]["seen_upto"]["id"], 2)

    def test_114_mark_cannot_skip_beyond_fixed_queue_boundary(self):
        self.session("a", [(1, "user"), (2, "assistant")])
        self.candidates()
        self.session("a", [(3, "user")])
        with self.assertRaisesRegex(self.sd.StateError, "boundary"):
            self.call(self.sd.mark, ["a"], "not read", 3)
        self.assertEqual(self.work()["pending"]["a"]["upto"], 2)
        self.assertEqual(self.sd._load(), {})

    def test_114_prune_retains_watermark_for_existing_sessions(self):
        self.session("a", [(1, "user"), (2, "assistant")])
        self.sd._save({"a": {"at": "2000-01-01 00:00:00", "note": "old", "seen_upto": {"id": 2, "timestamp": self.NOW}}})
        self.call(self.sd.prune, 30)
        self.assertEqual(self.sd._load()["a"]["seen_upto"]["id"], 2)


class Backup114(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(prefix="obsidian-backup-114-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        spec = importlib.util.spec_from_file_location("payload.scripts.backup114", DEDUPE.with_name("vault_backup.py"))
        self.b = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.b)
        self.b.VAULT = self.root / "vault"
        self.b.VAULT.mkdir()
        (self.b.VAULT / "note.md").write_text("test note", encoding="utf-8")
        self.b.DEST = self.root / "backups"
        self.state = self.root / "seen.json"
        self.state.write_text("{}", encoding="utf-8")
        self.work = Path(str(self.state) + ".work.json")
        self.work.write_text(json.dumps({"version": 1, "pending": {}, "operations": {}, "marks": {}}), encoding="utf-8")
        env = mock.patch.dict(os.environ, {"OBSIDIAN_SESSION_STATE": str(self.state), "HOME": str(self.root),
                                           "USERPROFILE": str(self.root), "LOCALAPPDATA": str(self.root / "local")})
        env.start()
        self.addCleanup(env.stop)

    def test_114_backup_naming_and_rotation_share_the_lock(self):
        locked = False
        @contextlib.contextmanager
        def lock():
            nonlocal locked
            locked = True
            try:
                yield
            finally:
                locked = False
        unique, gfs = self.b._unique_target, self.b._gfs_keep
        def checked_unique(stamp):
            self.assertTrue(locked)
            return unique(stamp)
        def checked_gfs(paths):
            self.assertTrue(locked)
            return gfs(paths)
        with mock.patch.object(self.b, "_vault_lock", lock), mock.patch.object(self.b, "_unique_target", checked_unique), mock.patch.object(self.b, "_gfs_keep", checked_gfs):
            _, code = self.b.backup()
        self.assertEqual(code, 0)

    def test_114_gfs_uses_time_not_filename_order(self):
        old, new = self.root / "vault-z.zip", self.root / "vault-a.zip"
        for path, stamp in [(old, 1_700_000_000), (new, 1_800_000_000)]:
            path.touch()
            os.utime(path, (stamp, stamp))
        self.b.KEEP_DAILY = self.b.KEEP_WEEKLY = self.b.KEEP_MONTHLY = 1
        self.assertEqual(self.b._gfs_keep([new, old]), {new})

    def test_114_backup_includes_work_and_preserves_good_zip_on_bad_queue(self):
        import zipfile
        archive, code = self.b.backup()
        self.assertEqual(code, 0)
        with zipfile.ZipFile(archive) as z:
            self.assertEqual(z.read("_system/obsidian_processed_sessions.json.work.json"), self.work.read_bytes())
        self.work.write_text("{broken", encoding="utf-8")
        # These warnings are expected only for the deliberately damaged queue.
        with contextlib.redirect_stdout(io.StringIO()) as warnings:
            incomplete, code = self.b.backup()
        self.assertEqual(code, 4)
        self.assertIn("could not read maintenance state or queue", warnings.getvalue())
        self.assertIn("backup INCOMPLETE", warnings.getvalue())
        self.assertIn("rotation skipped", warnings.getvalue())
        self.assertTrue(incomplete.name.endswith(".incomplete.quarantine"))
        self.assertTrue(archive.exists())

    def test_114_backup_filters_secret_names_without_reading_them(self):
        for name in [".env", ".env.local", "sub/google_token.json", "google_client_secret.json", ".OBSIDIAN/plugins/x/data.json", "private.pem"]:
            self.assertTrue(self.b._is_secret(name), name)
        self.assertFalse(self.b._is_secret("wiki/Token budgets.md"))

    def test_114_backup_rejects_nested_destination_and_linked_source(self):
        self.b.DEST = self.b.VAULT / "backups"
        with self.assertRaisesRegex(OSError, "outside"):
            self.b.backup()
        self.b.DEST = self.root / "backups"
        import subprocess
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "public.md").write_text("synthetic fixture", encoding="utf-8")
        link = self.b.VAULT / "linked"
        if os.name == "nt":
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
            self.assertEqual(result.returncode, 0)
        else:
            link.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(OSError, "linked"):
            self.b.backup()

    def test_114_zip_manifest_cannot_read_outside_archive(self):
        import hashlib
        import zipfile
        outside = self.root / "sentinel.md"
        outside.write_bytes(b"synthetic public fixture")
        archive = self.root / "evil.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(self.b.MANIFEST_NAME, json.dumps({
                "schema": self.b.BACKUP_SCHEMA, "vault_id": self.b.vault_id(self.b.VAULT),
                "files": {outside.as_posix(): {"sha256": hashlib.sha256(outside.read_bytes()).hexdigest()}},
            }))
        self.assertFalse(self.b.verify(archive))


if __name__ == "__main__":
    unittest.main(verbosity=2)
