"""Verify catalog and request behavior without using provider accounts."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import unittest
from unittest.mock import patch

from cm1b_install import maintenance_providers as providers


class MaintenanceProvidersTests(unittest.TestCase):
    def test_go_catalog_filters_modalities_and_carries_session(self):
        requests = []

        class Api(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, body, *, status=200):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def do_GET(self):
                requests.append((self.command, self.path))
                self.reply({"data": [
                    {"id": "assistant-fixture", "name": "Fixture", "type": "chat",
                     "capabilities": {"reasoning": {"effort": ["low", "max"]}}},
                    {"id": "embedding-fixture", "type": "embedding"},
                ]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, self.headers["x-opencode-session"], self.headers["Authorization"], body))
                self.reply({"model": body["model"], "choices": [{"finish_reason": "stop", "message":
                            {"role": "assistant", "content": "Completed"}}]})

        with HTTPServer(("127.0.0.1", 0), Api) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            endpoint = f"http://127.0.0.1:{server.server_port}/v1"
            try:
                with patch.object(providers, "GO_MODELS", endpoint + "/models"), patch.object(
                        providers, "GO_BASE", endpoint), patch.object(providers, "env_credential", return_value="fixture"):
                    options = providers.model_catalog("go-api")
                    selection = providers.ProviderSelection("go-api", options[0].id, "max")
                    self.assertEqual(options, (providers.ModelOption("assistant-fixture", "Fixture", ("", "low", "max")),))
                    self.assertEqual(providers.text_reply(selection, [{"role": "user", "content": "Synthetic input"}],
                                                         "ses_fixture1234"), "Completed")
                    with self.assertRaisesRegex(providers.ProviderError, "stable archive session"):
                        providers.text_reply(selection, [], "")
            finally:
                server.shutdown()
                worker.join(timeout=5)
        self.assertEqual(requests[0], ("GET", "/v1/models"))
        self.assertEqual(len(requests), 2)
        route, session, authorization, body = requests[1]
        self.assertEqual((route, session, authorization), ("/v1/chat/completions", "ses_fixture1234", "Bearer fixture"))
        self.assertEqual(body["reasoning_effort"], "max")
        self.assertNotIn("tools", body)

    def test_invalid_destinations_and_incomplete_replies_fail_closed(self):
        for url in ("http://models.example/v1", "https://user:fixture@localhost/v1", "https://example.test/?key=x"):
            with self.assertRaises(providers.ProviderError):
                providers.ProviderSelection("chat-api", "fixture", base_url=url).checked()
        one = providers.ProviderSelection("chat-api", "fixture", base_url="https://models.example/v1",
                                          key_env="FIRST_MODEL_KEY").checked()
        two = providers.ProviderSelection("chat-api", "fixture", base_url="https://models.example/v1",
                                          key_env="SECOND_MODEL_KEY").checked()
        self.assertNotEqual(one.route, two.route)
        self.assertTrue(providers.valid_route(one.route))
        with self.assertRaisesRegex(providers.ProviderError, "complete text-only"):
            providers._assistant_text({"model": "fixture", "choices": [{"finish_reason": "tool_calls",
                                      "message": {"role": "assistant", "content": "incomplete"}}]}, "fixture")
        with self.assertRaisesRegex(providers.ProviderError, "single archive turn"):
            providers._codex_text('{"type":"item.completed","item":{"type":"agent_message","text":"partial"}}')

    def test_agy_stream_json_parser_and_variants(self):
        for slug, effort in (
            ("gemini-helium-high", "high"),
            ("gemini-4-neon-xhigh", "xhigh"),
            ("gemini-4-carbon-medium", "medium"),
            ("claude-sonnet-5-5-low", "low"),
        ):
            sel = providers.ProviderSelection("agy", slug, effort).checked()
            self.assertEqual(sel.route, ("agy", slug, effort))
        ok_lines = [
            json.dumps({"event": "init", "init": {"model": "gemini-helium-high", "permission_mode": "strict"}}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "step_index": 0, "text_delta": '{"proposals": []}'}}),
            json.dumps({"event": "result", "result": {"status": "ok", "response": '{"proposals": []}'}}),
        ]
        self.assertEqual(providers._agy_text(ok_lines, "gemini-helium-high"), '{"proposals": []}')
        tool_lines = [
            json.dumps({"event": "init", "init": {"model": "gemini-helium-high"}}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_info": {"name": "read_file"}}}),
        ]
        with self.assertRaisesRegex(providers.ProviderError, "tool"):
            providers._agy_text(tool_lines, "gemini-helium-high")
        err_lines = [
            json.dumps({"event": "init", "init": {"model": "gemini-helium-high"}}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "error_message"}}),
        ]
        with self.assertRaisesRegex(providers.ProviderError, "did not complete"):
            providers._agy_text(err_lines, "gemini-helium-high")

    def test_text_reply_tolerates_windows_tempdir_cleanup_permission_error(self):
        sel = providers.ProviderSelection("agy", "gemini-helium-high", "high")
        msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "[]"}]
        real_td = providers.TemporaryDirectory

        class LockedCleanupDir:
            def __init__(self, *args, **kwargs):
                self.ignore = kwargs.get("ignore_cleanup_errors", False)
                self._inner = real_td(*args, **kwargs)

            def __enter__(self):
                return self._inner.__enter__()

            def __exit__(self, exc_type, exc, tb):
                self._inner.__exit__(exc_type, exc, tb)
                if not self.ignore:
                    raise PermissionError("simulated WinError 32")
                return False

        with patch.object(providers, "TemporaryDirectory", LockedCleanupDir), \
                patch.object(providers, "native_cli", return_value=providers.Path("agy.exe")), \
                patch.object(providers, "_agy_reply", return_value='{"proposals": []}'):
            self.assertEqual(providers.text_reply(sel, msgs, "ses_locked1234"), '{"proposals": []}')


if __name__ == "__main__":
    unittest.main()
