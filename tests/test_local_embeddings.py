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
