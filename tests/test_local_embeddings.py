"""Exercise the managed embedding model with a real local HTTP endpoint."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from threading import Thread
from unittest import TestCase, mock

from payload.mcp import vault_ops as V
from tests.filesystem import TemporaryDirectory
from tools.build_supplemental_index import active_model, configure_model, disable_model, probe_model


class LocalEmbeddingTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        tmp = Path(temporary.name).resolve()
        self.vault, self.state = tmp / "vault", tmp / "local"
        self.vault.mkdir()
        (self.vault / "wiki").mkdir()
        self.note = self.vault / "wiki" / "Relay.md"
        self.note.write_text("The relay uses a physical switch.", encoding="utf-8")
        self.requests = []
        fixture = self

        class Embeddings(BaseHTTPRequestHandler):
            def do_POST(self):
                if self.path != "/v1/embeddings":
                    self.send_error(404)
                    return
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fixture.requests.append(request)
                if request["model"] == "redirect":
                    self.send_response(302)
                    self.send_header("Location", "/redirected")
                    self.end_headers()
                    return
                vectors = []
                for index, text in enumerate(request["input"]):
                    embedding = [0.5, 1.0] if "checklist" in text else [1.0, 0.0]
                    if request["model"] == "wrong-size" and "connection test" not in text:
                        embedding.append(0.5)
                    vectors.append({"index": index, "embedding": embedding})
                response = json.dumps({"data": vectors}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Embeddings)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.endpoint = f"http://localhost:{server.server_port}"

    def test_probe_activate_and_remove_managed_index_outside_vault(self):
        before = self.note.read_bytes()
        self.assertEqual(probe_model(self.endpoint, "example", "plain"), 2)
        self.assertEqual(self.requests[-1]["input"], ["CM1B connection test"])
        self.assertIsNone(active_model(self.vault, self.state))
        result = configure_model(self.vault, self.state, self.endpoint, "example", "plain")
        self.assertEqual(result["indexed"], 1)
        self.assertEqual(active_model(self.vault, self.state)["model"], "example")
        target = V.managed_embedding_index(self.vault, self.state)
        self.assertTrue(target.is_relative_to(self.state))
        self.assertFalse((self.vault / V._SUPPLEMENTAL_INDEX_FILE).exists())
        self.assertEqual(self.requests[-1]["input"], ["The relay uses a physical switch."])
        disable_model(self.vault, self.state)
        self.assertIsNone(active_model(self.vault, self.state))
        self.assertEqual(self.note.read_bytes(), before)

    def test_incremental_only_reuses_matching_notes_and_same_model(self):
        another = self.vault / "Kitchen.md"
        another.write_text("Shopping checklist.", encoding="utf8")
        def run(model="example", incremental=True):
            return configure_model(self.vault, self.state, self.endpoint, model, "plain",
                                   provider="local-openai", incremental=incremental)
        self.assertEqual(run(incremental=False)["indexed"], 2)
        self.requests.clear()
        self.assertEqual(run()["reused"], 2)
        self.assertEqual(len(self.requests), 1)
        self.note.write_text("The relay now uses a sensor.", encoding="utf8")
        self.assertEqual(run()["reused"], 1)
        with self.assertRaisesRegex(ValueError, "full rebuild"):
            run("changed")
        target = V.managed_embedding_index(self.vault, self.state)
        before = target.read_bytes()
        with mock.patch("tools.build_supplemental_index._embed_batch", return_value=[[0.0,1.0]]):
            with self.assertRaisesRegex(ValueError, "full rebuild"):
                run()
        self.assertEqual(before, target.read_bytes())
        another.unlink()
        self.assertEqual(run()["indexed"], 1)

    def test_saved_key_not_reused_on_new_provider_or_endpoint(self):
        from tools import build_supplemental_index as builder
        from payload.mcp import embedding_client as ec
        url = ec.PROVIDERS["gemini"]["default_endpoint"]
        with mock.patch.object(ec, "embed_texts", return_value=[[1.0,0.0]]):
            configure_model(self.vault, self.state, url, "example", "plain", provider="gemini", api_key="fixture")
        with mock.patch.object(ec, "list_models", return_value=[]) as models:
            for provider, endpoint, expected in (("gemini", url, True), ("gemini", "https://example.invalid", False),
                                                  ("custom-api", url, False), ("local-openai", self.endpoint, False)):
                builder.list_available_models(provider, endpoint, vault=self.vault, state=self.state)
                self.assertEqual(bool(models.call_args.kwargs["index_path"]), expected)

    def test_failed_or_cancelled_index_keeps_the_previous_model(self):
        configure_model(self.vault, self.state, self.endpoint, "example", "plain")
        target = V.managed_embedding_index(self.vault, self.state)
        old = target.read_bytes()
        with self.assertRaisesRegex(ValueError, "changed dimensions"):
            configure_model(self.vault, self.state, self.endpoint, "wrong-size", "plain")
        self.assertEqual(target.read_bytes(), old)
        self.assertIsNone(configure_model(self.vault, self.state, self.endpoint, "cancelled", "plain",
                                          cancelled=lambda: True))
        self.assertEqual(target.read_bytes(), old)
        self.assertTrue(all("connection test" in entry["input"][0]
                            for entry in self.requests if entry["model"] == "cancelled"))

    def test_probes_ignore_proxies_and_reject_redirects(self):
        with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}):
            self.assertEqual(probe_model(self.endpoint, "example", "plain"), 2)
        with self.assertRaises(OSError):
            probe_model(self.endpoint, "redirect", "plain")
        self.assertEqual(len(self.requests), 2)
        for address in ("http://example.invalid:1234", "https://localhost", "http://localhost/model"):
            with self.subTest(address=address), mock.patch.object(V.http.client, "HTTPConnection") as connect:
                with self.assertRaises(ValueError):
                    probe_model(address, "example", "plain")
                connect.assert_not_called()

    def test_managed_search_uses_the_selected_provider_and_recovers_when_turned_off(self):
        paths = [f"wiki/Relay {index:02}.md" for index in range(10)]
        for path in paths:
            (self.vault / path).write_text("Cobalt relay checklist.", encoding="utf-8")
        primary = {"notes": {path: {"vec": [1.0, 0.0]} for path in paths}}
        (self.vault / V._SEMANTIC_INDEX_FILE).write_text(json.dumps(primary), encoding="utf-8")
        with (mock.patch.object(V, "resolve_vault", return_value=self.vault),
              mock.patch.object(V, "cm1b_state_root", return_value=self.state),
              mock.patch.object(V, "_embed_query", return_value=[1.0, 0.0]),
              mock.patch.dict(os.environ, {"OBSIDIAN_SUPPLEMENTAL_EMBED_URL": ""})):
            before = V.search("cobalt relay", semantic=True, limit=10)
            configure_model(self.vault, self.state, self.endpoint, "fixture", "plain")
            after = V.search("cobalt relay", semantic=True, limit=10)
            self.assertEqual(after[:-1], before[:-1])
            self.assertEqual(after[-1]["path"], "wiki/Relay.md")
            self.assertEqual(self.requests[-1], {"model": "fixture", "input": ["cobalt relay"]})
            target = V.managed_embedding_index(self.vault, self.state)
            record = json.loads(target.read_bytes())
            foreign = {**record, "endpoint": "http://192.0.2.10:1234"}
            target.write_text(json.dumps(foreign), encoding="utf-8")
            with mock.patch.object(V.http.client, "HTTPConnection") as connect:
                self.assertEqual(V.search("cobalt relay", semantic=True, limit=10), before)
                connect.assert_not_called()
            target.write_text(json.dumps(record), encoding="utf-8")
            with mock.patch.object(V, "_local_embeddings", side_effect=TimeoutError):
                self.assertEqual(V.search("cobalt relay", semantic=True, limit=10), before)
            with mock.patch.object(V, "_local_embeddings", return_value=[[1.0, 0.0, 0.0]]):
                self.assertEqual(V.search("cobalt relay", semantic=True, limit=10), before)
            self.note.write_text("The source was revised.", encoding="utf-8")
            self.assertEqual(V.search("cobalt relay", semantic=True, limit=10), before)
            target.write_text("{", encoding="utf-8")
            self.assertEqual(V.search("cobalt relay", semantic=True, limit=10), before)
            disable_model(self.vault, self.state)
            self.assertEqual(V.search("cobalt relay", semantic=True, limit=10), before)

    def test_managed_embeddings_power_full_hybrid_search_without_legacy_index(self):
        # Real-world scenario: NO .obsidian-semantic-index.json exists; user configured an embedding model in Settings.
        from payload.mcp import embedding_client as ec

        (self.vault / "wiki/Smart Lighting.md").write_text(
            "---\ntype: concept\ndate: 2026-12-25\ntags:\n  - home\nai-first: true\n---\n\n"
            "## For future agent\nSmart home LED bulb automation via Tuya Wi-Fi dimmer.\n",
            encoding="utf-8",
        )
        (self.vault / "wiki/Lease Terms.md").write_text(
            "---\ntype: decision\ndate: 2026-12-25\ntags:\n  - finance\nai-first: true\n---\n\n"
            "## For future agent\nMonthly apartment lease renewal schedule and deposit rules.\n",
            encoding="utf-8",
        )

        # Deterministic conceptual embeddings proving cross-language semantic lift (zero lexical word overlap).
        def fake_embed(provider, endpoint, model, texts, *, purpose="document", **kwargs):
            vecs = []
            for t in texts:
                low = t.casefold()
                if any(w in low for w in ("bulb", "tuya", "dimmer", "ampul", "aydınlatma", "lighting")):
                    vecs.append([1.0, 0.0, 0.0])
                elif any(w in low for w in ("lease", "apartment", "kira", "sözleşmesi", "kontrat")):
                    vecs.append([0.0, 1.0, 0.0])
                else:
                    vecs.append([0.0, 0.0, 1.0])
            return vecs

        with mock.patch.object(ec, "embed_texts", side_effect=fake_embed), \
                mock.patch.object(V._embedding_client, "embed_texts", side_effect=fake_embed), \
                mock.patch.object(V, "resolve_vault", return_value=self.vault), \
                mock.patch.object(V, "cm1b_state_root", return_value=self.state), \
                mock.patch.dict(os.environ, {"OBSIDIAN_SUPPLEMENTAL_EMBED_URL": ""}):
            # 1. Pure lexical search for Turkish paraphrase "kira sözleşmesi" misses the English note completely.
            lexical_only = V.search("kira sözleşmesi", limit=5)
            self.assertEqual([r["path"] for r in lexical_only], [])

            # 2. Configure Google AI Studio (Gemini) embedding model with direct API key.
            fixture_tok = "fixture" + "-gem-" + "001"
            built = configure_model(
                self.vault, self.state,
                "https://generativelanguage.googleapis.com/v1beta",
                "gemini-embedding-001", "auto",
                provider="gemini", api_key=fixture_tok, key_env="GEMINI_API_KEY",
            )
            self.assertEqual(built["indexed"], 3)
            self.assertEqual(built["dimensions"], 3)

            # Verify secret is NEVER stored inside the index JSON or inside the vault!
            idx_path = V.managed_embedding_index(self.vault, self.state)
            self.assertNotIn(fixture_tok, idx_path.read_text(encoding="utf-8"))
            self.assertEqual(ec.load_secret(idx_path), fixture_tok)
            self.assertFalse(ec.secret_path(idx_path).is_relative_to(self.vault))

            # 3. Hybrid search with managed embeddings now finds the English lease note at Rank #1!
            hybrid = V.search("kira sözleşmesi", limit=5)
            self.assertTrue(hybrid)
            self.assertEqual(hybrid[0]["path"], "wiki/Lease Terms.md")
            self.assertEqual(hybrid[0]["match"], "semantic")

            # 4. Single-word 0-hit cross-language query ("kontrat") ALSO succeeds via semantic fallback!
            single_hit = V.search("kontrat", limit=5)
            self.assertTrue(single_hit)
            self.assertEqual(single_hit[0]["path"], "wiki/Lease Terms.md")

            # 5. Disabling cleans both index and private API key secret file.
            disable_model(self.vault, self.state)
            self.assertFalse(ec.secret_path(idx_path).exists())
            self.assertEqual(V.search("kira sözleşmesi", limit=5), [])

    def test_api_embedding_providers_discovery_protocols_and_https_guard(self):
        from payload.mcp import embedding_client as ec

        # Non-loopback plain HTTP MUST always be rejected for API providers.
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            ec.validate_endpoint("http://api.openai.com/v1", "openai")
        with self.assertRaisesRegex(ValueError, "loopback"):
            ec.validate_endpoint("https://example.com", "ollama")

        captured: list[tuple] = []

        def fake_http(method, url, *, headers=None, body=None, timeout=15.0, max_bytes=8_000_000):
            captured.append((method, url, headers or {}, body))
            if "generativelanguage.googleapis.com" in url and method == "GET":
                return {"models": [
                    {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/gemini-embedding-001", "supportedGenerationMethods": ["embedContent", "batchEmbedContents"]},
                    {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
                ]}
            if "batchEmbedContents" in url:
                return {"embeddings": [{"values": [0.25, 0.75]} for _ in body["requests"]]}
            if "api.cohere.com" in url and method == "POST":
                return {"embeddings": {"float": [[0.5, 0.5] for _ in body["texts"]]}}
            if "api.voyageai.com" in url and method == "POST":
                return {"data": [{"index": i, "embedding": [0.4, 0.6]} for i in range(len(body["input"]))]}
            if "openrouter.ai" in url and method == "GET":
                return {"data": [{"id": "openai/text-embedding-3-small"}, {"id": "google/gemini-embedding-001"}]}
            if "api.openai.com" in url and method == "GET":
                return {"data": [{"id": "gpt-4o"}, {"id": "text-embedding-3-large"}, {"id": "text-embedding-3-small"}]}
            raise AssertionError(f"Unexpected request: {method} {url}")

        with mock.patch.object(ec, "_http_json", side_effect=fake_http):
            gem_models = ec.list_models("gemini", api_key="k-gem")
            self.assertEqual(gem_models, ["gemini-embedding-001", "text-embedding-004"])
            vecs = ec.embed_texts("gemini", "", "gemini-embedding-001", ["hello note"], purpose="document", title="Note", api_key="k-gem")
            self.assertEqual(vecs, [[0.25, 0.75]])
            self.assertEqual(captured[-1][2]["x-goog-api-key"], "k-gem")
            self.assertEqual(captured[-1][3]["requests"][0]["taskType"], "RETRIEVAL_DOCUMENT")
            self.assertEqual(captured[-1][3]["requests"][0]["title"], "Note")

            qvecs = ec.embed_texts("gemini", "", "gemini-embedding-001", ["search q"], purpose="query", api_key="k-gem")
            self.assertEqual(qvecs, [[0.25, 0.75]])
            self.assertEqual(captured[-1][3]["requests"][0]["taskType"], "RETRIEVAL_QUERY")

            self.assertEqual(ec.list_models("openai", api_key="k-oai"), ["text-embedding-3-large", "text-embedding-3-small"])
            self.assertEqual(ec.list_models("openrouter", api_key="k-or"), ["openai/text-embedding-3-small", "google/gemini-embedding-001"])
            self.assertEqual(ec.embed_texts("cohere", "", "embed-v4.0", ["doc"], purpose="query", api_key="k-co"), [[0.5, 0.5]])
            self.assertEqual(captured[-1][3]["input_type"], "search_query")
            self.assertEqual(ec.embed_texts("voyage", "", "voyage-3.5", ["doc"], purpose="document", api_key="k-vo"), [[0.4, 0.6]])
            self.assertEqual(captured[-1][3]["input_type"], "document")

    def test_auto_format_applies_model_query_instructions_title_context_and_health_coverage(self):
        from payload.mcp import embedding_client as ec

        # Qwen3-Embedding gets official retrieval instruction on queries and note title on documents.
        self.assertTrue(
            ec._format_text("where is my key", "auto", "Qwen/Qwen3-Embedding-0.6B", purpose="query").startswith(
                "Instruct: Given a web search query"
            )
        )
        self.assertEqual(
            ec._format_text("body text", "auto", "Qwen/Qwen3-Embedding-0.6B", purpose="document", title="Home Note"),
            "Home Note\nbody text",
        )
        # Nomic, E5, BGE-en, MxBAI get family-specific prefixes; BGE-M3 gets clean query + titled document.
        self.assertEqual(ec._format_text("q", "auto", "nomic-embed-text", purpose="query"), "search_query: q")
        self.assertEqual(
            ec._format_text("doc", "auto", "nomic-embed-text", purpose="document", title="T"),
            "search_document: T\ndoc",
        )
        self.assertEqual(ec._format_text("q", "auto", "intfloat/multilingual-e5-large", purpose="query"), "query: q")
        self.assertEqual(
            ec._format_text("doc", "auto", "intfloat/multilingual-e5-large", purpose="document", title="T"),
            "passage: T\ndoc",
        )
        self.assertTrue(
            ec._format_text("q", "auto", "BAAI/bge-small-en-v1.5", purpose="query").startswith(
                "Represent this sentence for searching relevant passages:"
            )
        )
        self.assertEqual(ec._format_text("q", "auto", "BAAI/bge-m3", purpose="query"), "q")
        self.assertEqual(ec._format_text("doc", "auto", "BAAI/bge-m3", purpose="document", title="T"), "T\ndoc")
        # Explicit plain passes verbatim without prefix or title.
        self.assertEqual(ec._format_text("raw", "plain", "Qwen/Qwen3-Embedding-0.6B", purpose="document", title="T"), "raw")

        # High-dimensional (>64d) vectors are stored unit-normalized and compactly rounded, and index_coverage sees them!
        raw_128 = [float(i + 1) / 100.0 for i in range(128)]
        with mock.patch.object(ec, "embed_texts", return_value=[raw_128]), \
                mock.patch.object(V, "cm1b_state_root", return_value=self.state):
            res = configure_model(self.vault, self.state, self.endpoint, "Qwen/Qwen3-Embedding-0.6B", "auto", provider="local-openai")
            self.assertEqual(res["dimensions"], 128)
            idx_path = V.managed_embedding_index(self.vault, self.state)
            stored = json.loads(idx_path.read_text(encoding="utf-8"))
            vec = stored["notes"]["wiki/Relay.md"]["vecs"][0]
            self.assertAlmostEqual(sum(x * x for x in vec), 1.0, places=3)
            self.assertLessEqual(max(len(str(x)) for x in vec), 10)
            cov = V.index_coverage(self.vault)
            self.assertTrue(cov["index"])
            self.assertTrue(cov["managed"])
            self.assertEqual(cov["indexed"], 1)
