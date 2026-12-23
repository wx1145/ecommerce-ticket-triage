from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from tests.support import workspace
from ticket_triage.backends import RuleBasedBackend
from ticket_triage.models import Ticket
from ticket_triage.pipeline import analyze_tickets, save_queue
from ticket_triage.review_server import create_server
from ticket_triage.review_state import ReviewStore


class ReviewServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._ctx = workspace()
        self.tmp = self._ctx.__enter__()
        queue = analyze_tickets(
            [
                Ticket("S-1", "电商平台", "商品坏了，订单号 ORD-1，申请换货"),
                Ticket("S-2", "短信", "快递还没到，订单号 ORD-2，帮我查一下"),
            ],
            RuleBasedBackend(),
        )
        run_id = uuid.uuid4().hex[:8]
        self.queue_path = Path(self.tmp) / f"queue-{run_id}.json"
        self.output_path = Path(self.tmp) / f"reviewed-{run_id}.xlsx"
        save_queue(self.queue_path, queue)
        store = ReviewStore.from_file(self.queue_path, self.output_path)
        self.server = create_server(store, host="127.0.0.1", port=0)
        self.token = getattr(self.server, "review_token")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self._ctx.__exit__(None, None, None)

    def _request(self, path: str, method: str = "GET", token: str | None = None, payload: dict | None = None):
        headers = {}
        data = None
        if token:
            headers["X-Review-Token"] = token
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    def test_full_http_review_and_export_flow(self) -> None:
        status, _, body = self._request("/")
        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        self.assertIn("售后工单审核台", html)
        self.assertNotIn("__REVIEW_TOKEN__", html)
        self.assertIn(self.token, html)

        status, _, _ = self._request("/api/queue")
        self.assertEqual(status, 401)
        status, _, body = self._request("/api/queue", token=self.token)
        self.assertEqual(status, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertEqual(len(data["items"]), 2)
        self.assertEqual(data["progress"]["pending"], 2)
        self.assertEqual(data["schema"]["categories"][0], "物流配送")

        # 未审核完不能导出
        status, _, body = self._request("/api/export", method="POST", token=self.token, payload={})
        self.assertEqual(status, 400)
        self.assertIn("待审核", json.loads(body.decode("utf-8"))["error"])

        # 非法字段被后端拒绝
        status, _, body = self._request(
            "/api/review",
            method="POST",
            token=self.token,
            payload={"ticket_id": "S-1", "decision": "approve", "reviewer": "tester", "fields": {"category": "乱写"}},
        )
        self.assertEqual(status, 400)
        self.assertIn("无效分类", json.loads(body.decode("utf-8"))["error"])

        payload = {
            "ticket_id": "S-1",
            "decision": "approve",
            "reviewer": "tester",
            "fields": {"category": "商品质量", "priority": "中", "requested_action": "换货", "reply_draft": "人工确认的回复"},
            "note": "已人工修改",
        }
        status, _, body = self._request("/api/review", method="POST", token=self.token, payload=payload)
        self.assertEqual(status, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["item"]["review"]["status"], "已修改")
        self.assertEqual(data["progress"]["pending"], 1)

        status, _, body = self._request(
            "/api/review",
            method="POST",
            token=self.token,
            payload={"ticket_id": "S-2", "decision": "approve", "reviewer": "tester"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body.decode("utf-8"))["progress"]["pending"], 0)

        status, _, body = self._request("/api/export", method="POST", token=self.token, payload={})
        self.assertEqual(status, 200)
        export = json.loads(body.decode("utf-8"))
        self.assertTrue(export["ok"])
        self.assertEqual(export["result"]["approved_rows"], 2)
        self.assertEqual(export["result"]["total_rows"], 2)
        self.assertTrue(self.output_path.is_file())

        status, _, _ = self._request("/api/download")
        self.assertEqual(status, 401)
        status, headers, body = self._request("/api/download", token=self.token)
        self.assertEqual(status, 200)
        self.assertIn("spreadsheetml", headers.get("Content-Type", ""))
        self.assertEqual(body[:2], b"PK")


if __name__ == "__main__":
    unittest.main()
