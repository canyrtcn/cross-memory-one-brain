"""Comprehensive unit & integration tests for the pure-stdlib CM1B retrieval engine.

Covers multilingual Turkish + English + CJK morphology, canonical dates, inbound wikilink
anchors, OOV typo recovery (with strict digit-ID safety), duration-aware supersession-cluster
recency, contextual chunking + aligned chunk-level hybrid fusion, and prefix stability.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import unittest
from unittest import mock

from payload.mcp import embedding_client as ec
from payload.mcp import search_engine as SE
from payload.mcp import vault_ops as V
from tests.filesystem import TemporaryDirectory
from tools.build_supplemental_index import configure_model


class SearchEngineMultilingualAndIRTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(prefix="cm1b-ir-")
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / "vault"
        self.state = self.root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self.addCleanup(self.tmp.cleanup)
        SE.clear_indexes()
        V._SCAN_CACHE.clear()
        V._scan_cache_chars = 0
        self.p_vault = mock.patch.object(V, "resolve_vault", return_value=self.vault)
        self.p_state = mock.patch.object(V, "cm1b_state_root", return_value=self.state)
        self.p_vault.start()
        self.p_state.start()
        self.addCleanup(self.p_vault.stop)
        self.addCleanup(self.p_state.stop)

    def put(self, rel: str, text: str) -> Path:
        p = self.vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def test_turkish_agglutination_softening_and_diacritic_free_queries(self):
        self.put("wiki/Kitap Listesi.md", "---\ntype: note\n---\nBu yıl okuduğum kitabın özeti ve yazar notları.")
        self.put("wiki/Aydınlatma Kurulumu.md", "---\ntype: note\n---\nOda ışığı ve Tuya ampul ayarları tamamlandı.")
        self.put("wiki/Diğer Not.md", "---\ntype: note\n---\nGenel toplantı gündemi ve alışveriş listesi.")

        # Consonant softening: kitabı / kitabın <-> kitap
        hits = V.search("kitap özeti", semantic=False)
        self.assertEqual(hits[0]["path"], "wiki/Kitap Listesi.md")

        # US-keyboard diacritic-free Turkish query matches Turkish diacritics cleanly
        hits_ascii = V.search("aydinlatma isik ayarlari", semantic=False)
        self.assertEqual(hits_ascii[0]["path"], "wiki/Aydınlatma Kurulumu.md")

    def test_english_porter_and_irregular_lemmas(self):
        self.put("wiki/Art Journal.md", "Melanie has been painting landscapes on canvas all summer.")
        self.put("wiki/Novel Notes.md", "Joanna wrote her debut screenplay during the winter retreat.")
        self.put("wiki/Unrelated.md", "Daily grocery checklist and errands.")

        self.assertEqual(V.search("What has Melanie painted?", semantic=False)[0]["path"], "wiki/Art Journal.md")
        self.assertEqual(V.search("writing screenplay", semantic=False)[0]["path"], "wiki/Novel Notes.md")

    def test_cjk_bigrams_and_short_meaningful_tokens(self):
        self.put("wiki/知識筆記.md", "知識管理系統可以整理長期記憶與連結。")
        self.put("wiki/AI Setup.md", "Configuring local AI inference on a UK cloud server with Go and 3D acceleration.")
        self.put("wiki/Filler.md", "General gardening tips and cooking recipes.")

        self.assertEqual(V.search("知識管理", semantic=False)[0]["path"], "wiki/知識筆記.md")
        self.assertEqual(V.search("AI UK Go", semantic=False)[0]["path"], "wiki/AI Setup.md")

    def test_canonical_bilingual_calendar_dates_and_may_not_dropped(self):
        self.put("wiki/May Meeting.md", "---\ndate: 2023-05-08\n---\nDiscussed roadtrip plans with friends.")
        self.put("wiki/Oct Meeting.md", "---\ndate: 2023-10-12\n---\nDiscussed roadtrip plans with friends.")

        # English prose month "May" MUST NOT be dropped as stopword and matches ISO 2023-05-08!
        en_hits = V.search("roadtrip plans on 8 May 2023", semantic=False)
        self.assertEqual(en_hits[0]["path"], "wiki/May Meeting.md")

        # Turkish prose month "Mayıs 2023" also matches ISO frontmatter date 2023-05-08!
        tr_hits = V.search("Mayıs 2023 roadtrip", semantic=False)
        self.assertEqual(tr_hits[0]["path"], "wiki/May Meeting.md")

    def test_inbound_wikilink_anchor_text_boosts_target_note(self):
        self.put("wiki/Project X.md", "Internal service architecture for distributed telemetry.")
        self.put("wiki/Overview.md", "See [[Project X|Apollo]] for telemetry specs.")
        self.put("wiki/Other.md", "General weekly meeting notes.")

        hits = V.search("Apollo telemetry", semantic=False)
        self.assertEqual(hits[0]["path"], "wiki/Project X.md")

    def test_typo_recovery_fixes_words_but_never_corrupts_numeric_ids(self):
        self.put("wiki/Festival.md", "Caroline and Melanie attended the pride festival downtown.")
        self.put("wiki/Ticket.md", "Release ticket EX-72 resolved the timeout.")

        # Typo "fesetival" recovers "festival"
        self.assertEqual(V.search("pride fesetival", semantic=False)[0]["path"], "wiki/Festival.md")
        # Numeric ID "EX-71" MUST NEVER fuzzy-match "EX-72"!
        self.assertEqual(V.search("EX-71", semantic=False), [])

    def test_duration_overrides_recency_while_supersession_cluster_resolves_conflicts(self):
        self.put("wiki/Log 01.md", "---\ndate: 2025-01-10\n---\n- Alice moved to Ankara and works at Acme.")
        self.put("wiki/Log 02.md", "---\ndate: 2025-06-20\n---\n- Alice moved to Izmir and works at Acme.")
        self.put("wiki/Friendship.md", "---\ndate: 2023-02-01\n---\nCaroline has known her friend group for four years.")
        self.put("wiki/Recent Chat.md", "---\ndate: 2026-12-01\n---\nCaroline talked about weekend weather.")

        # Competing dated cluster: newer fact wins!
        conflict_hits = V.search("Where does Alice work and live?", semantic=False)
        self.assertEqual(conflict_hits[0]["path"], "wiki/Log 02.md")

        # Historical cue: older fact wins!
        hist_hits = V.search("Where did Alice originally move?", semantic=False)
        self.assertEqual(hist_hits[0]["path"], "wiki/Log 01.md")

        # Duration query containing "current" MUST NOT trigger recency penalty against older relevant note!
        self.assertFalse(SE.is_current_intent("How long has Caroline had her current group of friends?", V._fold))
        dur_hits = V.search("How long has Caroline had her current group of friends?", semantic=False)
        self.assertEqual(dur_hits[0]["path"], "wiki/Friendship.md")

    def test_contextual_chunking_spans_and_aligned_chunk_hybrid_fusion(self):
        long_filler = " ".join(["General operational logistics and warehouse inventory notes."] * 40)
        self.put(
            "wiki/Target Note.md",
            "---\ndate: 2026-04-15\naliases: [Zephyr]\n---\n\n# Architecture\n\n"
            + long_filler
            + "\n\n## Storage Engine\n\nThe cobalt quantum relay calibrates latency via ceramic mirrors.\n",
        )
        self.put(
            "wiki/Distractor.md",
            "---\ndate: 2026-04-16\n---\n\n# Scattered\n\nCobalt discussion.\n\n"
            + long_filler
            + "\n\nMirrors in the hallway.\n",
        )

        def fake_embed(provider, endpoint, model, texts, *, purpose="document", **kwargs):
            out = []
            for t in texts:
                low = t.casefold()
                if "quantum" in low or "calibrates" in low or "kuantum" in low:
                    out.append([1.0, 0.0, 0.0])
                elif "cobalt" in low:
                    out.append([0.5, 0.5, 0.0])
                else:
                    out.append([0.0, 0.0, 1.0])
            return out

        with mock.patch.object(ec, "embed_texts", side_effect=fake_embed), \
                mock.patch.object(V._embedding_client, "embed_texts", side_effect=fake_embed), \
                mock.patch.dict(os.environ, {"OBSIDIAN_SUPPLEMENTAL_EMBED_URL": ""}):
            res = configure_model(
                self.vault, self.state, "http://127.0.0.1:1234",
                "Qwen/Qwen3-Embedding-0.6B", "auto", provider="local-openai",
            )
            self.assertEqual(res["indexed"], 2)
            idx_path = V.managed_embedding_index(self.vault, self.state)
            stored = json.loads(idx_path.read_text(encoding="utf-8"))
            self.assertEqual(stored.get("chunking"), "contextual-v2")
            target_rec = stored["notes"]["wiki/Target Note.md"]
            self.assertIn("spans", target_rec)
            self.assertEqual(len(target_rec["spans"]), len(target_rec["vecs"]))

            # Prefix stability: limit=1 is exact prefix of limit=5 and limit=10
            hits = V.search("cobalt quantum relay ceramic mirrors", limit=5, semantic=True)
            self.assertEqual(hits[0]["path"], "wiki/Target Note.md")
            self.assertEqual(V.search("cobalt quantum relay ceramic mirrors", limit=1, semantic=True), hits[:1])

            # Cross-language zero-lexical-overlap query succeeds cleanly via semantic fallback!
            tr_hits = V.search("kuantum kalibrasyon", limit=5, semantic=True)
            self.assertEqual(tr_hits[0]["path"], "wiki/Target Note.md")

    def test_daily_log_atomic_precision_and_supersession_permutation_under_dense_bias(self):
        # Distractor multi-bullet note splits query terms across two unrelated bullets in one chunk
        self.put(
            "wiki/Log 2025-01-05.md",
            "---\ndate: 2025-01-05\n---\n\n# Daily Log 2025-01-05\n\n"
            "- The primary editor for backend work is VS Code.\n"
            "- The lead engineer of Orion platform is Deniz.\n"
            "- Ordered replacement keyboard switches.\n"
            "- Checked quarterly cloud bill.\n"
            "- Booked dentist appointment.\n"
            "- Watered balcony plants.\n",
        )
        # Split-term false co-occurrence note (terms scattered across unrelated bullets)
        self.put(
            "wiki/Log 2025-01-08.md",
            "---\ndate: 2025-01-08\n---\n\n# Daily Log 2025-01-08\n\n"
            "- The primary editor for frontend work is Zed.\n"
            "- Migrated backend staging queue to Redis.\n"
            "- Reviewed Orion release checklist.\n"
            "- Cleaned local Docker cache.\n"
            "- Fixed printer paper jam.\n"
            "- Updated calendar reminders.\n",
        )
        # Newer competing dated fact update (same fact slot, different value)
        self.put(
            "wiki/Log 2025-01-12.md",
            "---\ndate: 2025-01-12\n---\n\n# Daily Log 2025-01-12\n\n"
            "- The primary editor for backend work is Helix.\n"
            "- Added dark mode toggle to settings.\n"
            "- Tested backup archive verification.\n"
            "- Packed travel adapter.\n"
            "- Read database indexing paper.\n"
            "- Synced audio notes.\n",
        )
        # Add 6 neutral notes so dense TM2C2 SNR/normalization activates realistically
        for i in range(6):
            self.put(
                f"wiki/Misc {i}.md",
                f"---\ndate: 2025-01-0{min(9, i+1)}\n---\n\nGeneral unrelated memo #{i} about coffee beans and hiking trails.\n",
            )

        # Simulate strong dense parametric bias favoring the OLDER note ("VS Code") by +0.25 cosine!
        def biased_embed(provider, endpoint, model, texts, *, purpose="document", **kwargs):
            out = []
            for t in texts:
                low = t.casefold()
                if purpose == "query":
                    out.append([1.0, 0.0, 0.0])
                elif "vs code" in low:
                    out.append([0.99, 0.14, 0.0])  # strong parametric bias toward stale fact
                elif "zed" in low:
                    out.append([0.85, 0.52, 0.0])  # split-bullet distractor
                elif "helix" in low:
                    out.append([0.74, 0.67, 0.0])  # lower cosine for newer niche fact
                else:
                    out.append([0.10, 0.20, 0.97])
            return out

        with mock.patch.object(ec, "embed_texts", side_effect=biased_embed), \
                mock.patch.object(V._embedding_client, "embed_texts", side_effect=biased_embed), \
                mock.patch.dict(os.environ, {"OBSIDIAN_SUPPLEMENTAL_EMBED_URL": ""}):
            configure_model(
                self.vault, self.state, "http://127.0.0.1:1234",
                "BAAI/bge-small-en-v1.5", "auto", provider="local-openai",
            )
            # Present-tense query -> Fix B permutes competing dated slot so newer (2025-01-12) takes #1, older stays #2!
            hits = V.search("What is the primary editor for backend work?", limit=5, semantic=True)
            self.assertEqual(hits[0]["path"], "wiki/Log 2025-01-12.md")
            self.assertEqual(hits[1]["path"], "wiki/Log 2025-01-05.md")

            # Pure lexical ALSO ranks the newer competing dated fact #1!
            lex_hits = V.search("What is the primary editor for backend work?", limit=5, semantic=False)
            self.assertEqual(lex_hits[0]["path"], "wiki/Log 2025-01-12.md")

            # Origin-intent query ("originally") must NOT permute newest above older!
            orig_hits = V.search("What was the primary editor for backend work originally?", limit=5, semantic=True)
            self.assertEqual(orig_hits[0]["path"], "wiki/Log 2025-01-05.md")


if __name__ == "__main__":
    unittest.main()
