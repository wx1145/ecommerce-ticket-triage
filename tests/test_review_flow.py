from __future__ import annotations

import json
import unittest
import uuid
from pathlib import Path

from openpyxl import load_workbook

from tests.support import workspace
from ticket_triage.backends import RuleBasedBackend
from ticket_triage.excel_io import load_tickets
from ticket_triage.pipeline import analyze_tickets, load_queue, save_queue
from ticket_triage.review_state import ReviewError, ReviewStore
from ticket_triage.sample_data import generate_all


def _fields_from_item(item: dict) -> dict:
    analysis = item["analysis"]
    return {
        "category": analysis["category"],
        "priority": analysis["priority"],
        "order_id": analysis["order_id"],
        "product": analysis["product"],
        "issue_summary": analysis["issue_summary"],
        "requested_action": analysis["requested_action"],
        "reply_draft": item["reply_draft"],
    }


class ReviewFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self._ctx = workspace()
        self.tmp = self._ctx.__enter__()
        sample_path, _ = generate_all(self.tmp)
        queue = analyze_tickets(load_tickets(sample_path), RuleBasedBackend())
        run_id = uuid.uuid4().hex[:8]
        self.queue_path = Path(self.tmp) / f"review_queue-{run_id}.json"
        self.output_path = Path(self.tmp) / f"reviewed-{run_id}.xlsx"
        save_queue(self.queue_path, queue)
        self.store = ReviewStore.from_file(self.queue_path, self.output_path)

    def tearDown(self) -> None:
        self._ctx.__exit__(None, None, None)

    def test_export_blocked_until_all_reviewed(self) -> None:
        self.assertEqual(self.store.progress()["pending"], 12)
        with self.assertRaisesRegex(ReviewError, "待审核"):
            self.store.export()
        self.assertFalse(self.output_path.exists())

    def test_review_statuses_and_export_workbook(self) -> None:
        self.store.record_review("T-0001", "approve", "审核员A")
        item2 = self.store.record_review("T-0002", "approve", "审核员B", {"reply_draft": "人工修改后的回复"})
        self.assertEqual(item2["review"]["status"], "已修改")
        item3 = self.store.record_review("T-0003", "reject", "审核员B", note="线下已处理")
        self.assertEqual(item3["review"]["status"], "已退回")
        self.assertEqual(item3["review"]["note"], "线下已处理")

        with self.assertRaisesRegex(ReviewError, "无效分类"):
            self.store.record_review("T-0004", "approve", "审核员A", {"category": "乱写"})
        with self.assertRaisesRegex(ReviewError, "审核人不能为空"):
            self.store.record_review("T-0004", "approve", "  ")
        with self.assertRaisesRegex(ReviewError, "无效审核决定"):
            self.store.record_review("T-0004", "maybe", "审核员A")

        for item in self.store.snapshot()["items"]:
            if (item.get("review") or {}).get("status") == "待审核":
                self.store.record_review(
                    item["ticket"]["ticket_id"], "approve", "审核员A", _fields_from_item(item)
                )

        progress = self.store.progress()
        self.assertEqual(progress["pending"], 0)
        self.assertEqual(progress["total"], 12)
        self.assertEqual(progress["confirmed"], 10)
        self.assertEqual(progress["modified"], 1)
        self.assertEqual(progress["rejected"], 1)
        self.assertEqual(progress["approved_total"], 11)

        result = self.store.export()
        self.assertEqual(result["approved_rows"], 11)
        self.assertEqual(result["total_rows"], 12)
        self.assertTrue(self.output_path.is_file())

        workbook = load_workbook(self.output_path, read_only=True, data_only=True)
        try:
            self.assertEqual(workbook.sheetnames, ["人工确认回复", "全部工单", "运行信息"])
            approved = workbook["人工确认回复"]
            all_rows = workbook["全部工单"]
            approved_ids = [row[0] for row in approved.iter_rows(min_row=2, values_only=True)]
            all_ids = [row[0] for row in all_rows.iter_rows(min_row=2, values_only=True)]
            self.assertEqual(len(approved_ids), 11)
            self.assertEqual(len(all_ids), 12)
            self.assertNotIn("T-0003", approved_ids)
            self.assertIn("T-0003", all_ids)

            approved_dict = {row[0]: row for row in approved.iter_rows(min_row=2, values_only=True)}
            self.assertEqual(approved_dict["T-0002"][9], "人工修改后的回复")
            self.assertEqual(approved_dict["T-0002"][11], "已修改")
            self.assertEqual(approved_dict["T-0001"][11], "已确认")
            self.assertEqual(approved_dict["T-0001"][12], "审核员A")

            all_dict = {row[0]: row for row in all_rows.iter_rows(min_row=2, values_only=True)}
            self.assertEqual(all_dict["T-0003"][15], "已退回")
            self.assertEqual(all_dict["T-0003"][18], "线下已处理")
            headers = [cell.value for cell in all_rows[1]]
            self.assertIn("回复草稿", headers)
            self.assertIn("审核状态", headers)
        finally:
            workbook.close()

        saved = load_queue(self.queue_path)
        self.assertEqual(saved["items"][0]["review"]["status"], "已确认")
        self.assertIn("exported_at", saved["meta"])

        events_path = self.queue_path.with_name(self.queue_path.stem + ".events.jsonl")
        self.assertTrue(events_path.is_file())
        events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(events), 12)
        self.assertEqual(events[0]["ticket_id"], "T-0001")
        self.assertEqual(events[0]["status"], "已确认")


if __name__ == "__main__":
    unittest.main()
