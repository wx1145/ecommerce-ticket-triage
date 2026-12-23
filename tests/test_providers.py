from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from ticket_triage.providers import LLMError, OpenAICompatibleClient


class _StubServer:
    def __init__(self, responses: list[tuple[int, dict]]) -> None:
        self.responses = list(responses)
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # noqa: A003
                return

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body_raw = self.rfile.read(length)
                try:
                    body = json.loads(body_raw.decode("utf-8"))
                except json.JSONDecodeError:
                    body = None
                outer.requests.append(
                    {"path": self.path, "authorization": self.headers.get("Authorization"), "body": body}
                )
                if outer.responses:
                    status, payload = outer.responses.pop(0)
                else:
                    status, payload = 500, {"error": "no response queued"}
                data = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class ProviderTests(unittest.TestCase):
    def test_chat_success_and_request_shape(self) -> None:
        stub = _StubServer(
            [
                (
                    200,
                    {
                        "model": "fake-model",
                        "choices": [{"message": {"content": "你好"}}],
                        "usage": {"prompt_tokens": 11, "completion_tokens": 7},
                    },
                )
            ]
        )
        try:
            client = OpenAICompatibleClient(
                api_key="sk-test",
                base_url=stub.base_url,
                model="configured-model",
                max_retries=0,
                json_mode=True,
                thinking_mode="disabled",
            )
            result = client.chat([{"role": "user", "content": "hi"}], temperature=0.1, json_mode=True)
        finally:
            stub.close()
        self.assertEqual(result.content, "你好")
        self.assertEqual(result.input_tokens, 11)
        self.assertEqual(result.output_tokens, 7)
        self.assertEqual(result.model, "fake-model")
        self.assertGreaterEqual(result.latency_ms, 0)
        request = stub.requests[0]
        self.assertEqual(request["path"], "/v1/chat/completions")
        self.assertEqual(request["authorization"], "Bearer sk-test")
        self.assertEqual(request["body"]["model"], "configured-model")
        self.assertEqual(request["body"]["response_format"], {"type": "json_object"})
        self.assertEqual(request["body"]["thinking"], {"type": "disabled"})

    def test_retry_on_transient_server_error(self) -> None:
        stub = _StubServer(
            [
                (503, {"error": "busy"}),
                (200, {"choices": [{"message": {"content": "ok"}}]}),
            ]
        )
        try:
            client = OpenAICompatibleClient(
                api_key="sk-test", base_url=stub.base_url, model="m", max_retries=2
            )
            with mock.patch("ticket_triage.providers.time.sleep", return_value=None) as sleep_mock:
                result = client.chat([{"role": "user", "content": "hi"}])
            self.assertEqual(result.content, "ok")
            self.assertEqual(len(stub.requests), 2)
            self.assertNotIn("thinking", stub.requests[0]["body"])
            sleep_mock.assert_called_once()
        finally:
            stub.close()

    def test_auth_error_is_not_retried(self) -> None:
        stub = _StubServer([(401, {"error": {"message": "bad key"}})])
        try:
            client = OpenAICompatibleClient(
                api_key="sk-test", base_url=stub.base_url, model="m", max_retries=2
            )
            with self.assertRaises(LLMError) as ctx:
                client.chat([{"role": "user", "content": "hi"}])
            self.assertIn("401", str(ctx.exception))
            self.assertEqual(len(stub.requests), 1)
        finally:
            stub.close()


if __name__ == "__main__":
    unittest.main()
