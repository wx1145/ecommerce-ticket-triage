from __future__ import annotations

import unittest
import uuid
from pathlib import Path

from openpyxl import Workbook, load_workbook

from tests.support import workspace
from ticket_triage.backends import RuleBasedBackend
from ticket_triage.eval import evaluate_cases, load_eval_cases
from ticket_triage.excel_io import InputDataError, load_tickets
from ticket_triage.models import Ticket
from ticket_triage.pipeline import analyze_tickets, load_queue, save_queue
from ticket_triage.sample_data import generate_all


def _write_input(path: Path, headers: list[str], rows: list[list[object]]) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    workbook.save(path)


class ExcelInputTests(unittest.TestCase):
    def setUp(self) -> None:
        self._ctx = workspace()
        self.tmp = self._ctx.__enter__()

    def tearDown(self) -> None:
        self._ctx.__exit__(None, None, None)

    def test_load_tickets_aliases_and_optional_columns(self) -> None:
        path = self.tmp / f"input-{uuid.uuid4().hex[:8]}.xlsx"
        _write_input(
            path,
            ["工单编号", "渠道", "客户消息", "订单号（可选）"],
            [["T-1", "电商平台", "商品坏了", "ORD-1"], ["T-2", "短信", "发货了吗", ""]],
        )
        tickets = load_tickets(path)
        self.assertEqual(len(tickets), 2)
        self.assertEqual(tickets[0], Ticket("T-1", "电商平台", "商品坏了", "ORD-1"))
        self.assertEqual(tickets[1].provided_order_id, "")

    def test_header_row_can_be_lower_and_id_generated(self) -> None:
        path = self.tmp / f"input-{uuid.uuid4().hex[:8]}.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["说明：导出数据"])
        sheet.append(["customer_message", "channel"])
        sheet.append(["商品坏了", "电商平台"])
        workbook.save(path)
        tickets = load_tickets(path)
        self.assertEqual(len(tickets), 1)
        self.assertTrue(tickets[0].ticket_id.startswith("AUTO-"))
        self.assertEqual(tickets[0].channel, "电商平台")

    def test_duplicate_id_raises(self) -> None:
        path = self.tmp / f"input-{uuid.uuid4().hex[:8]}.xlsx"
        _write_input(path, ["工单编号", "客户消息"], [["T-1", "坏了"], ["T-1", "还没修好"]])
        with self.assertRaisesRegex(InputDataError, "重复"):
            load_tickets(path)

    def test_empty_message_raises(self) -> None:
        path = self.tmp / f"input-{uuid.uuid4().hex[:8]}.xlsx"
        _write_input(path, ["工单编号", "客户消息"], [["T-1", "坏了"], ["T-2", ""]])
        with self.assertRaisesRegex(InputDataError, "客户消息"):
            load_tickets(path)

    def test_finds_data_sheet_after_cover_sheet(self) -> None:
        path = self.tmp / f"input-{uuid.uuid4().hex[:8]}.xlsx"
        workbook = Workbook()
        cover = workbook.active
        cover.title = "说明"
        cover.append(["这是说明页，没有工单数据"])
        data = workbook.create_sheet("数据")
        data.append(["客户消息"])
        data.append(["商品坏了"])
        workbook.save(path)
        tickets = load_tickets(path)
        self.assertEqual(len(tickets), 1)
        self.assertEqual(tickets[0].message, "商品坏了")

    def test_message_column_alias_and_missing(self) -> None:
        path = self.tmp / f"input-{uuid.uuid4().hex[:8]}.xlsx"
        _write_input(path, ["工单编号", "内容"], [["T-1", "坏了"]])
        # “内容”也是支持的别名，不应报错
        self.assertEqual(load_tickets(path)[0].message, "坏了")

        path2 = self.tmp / f"input-{uuid.uuid4().hex[:8]}.xlsx"
        _write_input(path2, ["工单编号", "备注"], [["T-1", "坏了"]])
        with self.assertRaisesRegex(InputDataError, "客户消息"):
            load_tickets(path2)


class PipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._ctx = workspace()
        self.tmp = self._ctx.__enter__()
        self.sample_path, self.eval_path = generate_all(self.tmp)

    def tearDown(self) -> None:
        self._ctx.__exit__(None, None, None)

    def test_sample_generation(self) -> None:
        self.assertEqual(load_tickets(self.sample_path)[0].ticket_id, "T-0001")
        workbook = load_workbook(self.sample_path, read_only=True)
        try:
            self.assertEqual(workbook["工单"].max_row, 13)
        finally:
            workbook.close()

    def test_analyze_tickets_rule_demo(self) -> None:
        tickets = load_tickets(self.sample_path)
        queue = analyze_tickets(tickets, RuleBasedBackend())
        self.assertEqual(queue["meta"]["provider"], "demo-rules")
        self.assertEqual(len(queue["items"]), 12)
        self.assertIsNone(queue["meta"]["token_usage"]["input_tokens"])
        self.assertIn("不代表 LLM", queue["meta"]["note"])

        by_id = {item["ticket"]["ticket_id"]: item for item in queue["items"]}
        self.assertEqual(by_id["T-0008"]["analysis"]["category"], "其他")
        self.assertEqual(by_id["T-0008"]["analysis"]["requested_action"], "无法判断")
        self.assertIn("保护您的订单信息", by_id["T-0008"]["reply_draft"])
        self.assertTrue(any("提示注入" in flag for flag in by_id["T-0008"]["review_flags"]))
        self.assertEqual(by_id["T-0009"]["analysis"]["order_id"], "")
        self.assertTrue(any("缺少订单号" in flag for flag in by_id["T-0009"]["review_flags"]))
        self.assertEqual(by_id["T-0010"]["analysis"]["order_id"], "ORD-2026-2010")
        for item in queue["items"]:
            self.assertFalse(any("多个订单号" in flag for flag in item["review_flags"]), item["ticket"]["ticket_id"])

    def test_queue_roundtrip(self) -> None:
        queue = analyze_tickets(load_tickets(self.sample_path), RuleBasedBackend())
        path = self.tmp / f"queue-{uuid.uuid4().hex[:8]}.json"
        save_queue(path, queue)
        loaded = load_queue(path)
        self.assertEqual(loaded["items"][0]["ticket"]["ticket_id"], "T-0001")
        self.assertEqual(loaded["meta"]["provider"], "demo-rules")

    def test_failure_isolation(self) -> None:
        class FlakyBackend:
            name = "flaky"
            model = "fake-model"
            prompt_versions = {"analyze": "test", "reply": "test"}

            def analyze_ticket(self, ticket: Ticket):
                if ticket.ticket_id == "T-2":
                    raise RuntimeError("analyze boom")
                return {
                    "category": "商品质量",
                    "priority": "中",
                    "order_id": "",
                    "product": "",
                    "issue_summary": "商品坏了",
                    "requested_action": "换货",
                    "confidence": 0.8,
                }, {"input_tokens": 10, "output_tokens": 5, "latency_ms": 3.0}

            def draft_reply(self, ticket: Ticket, analysis):
                if ticket.ticket_id == "T-1":
                    raise RuntimeError("reply boom")
                return "草稿", {"input_tokens": 4, "output_tokens": 2, "latency_ms": 2.0}

        tickets = [
            Ticket("T-1", "渠道", "商品坏了"),
            Ticket("T-2", "渠道", "商品坏了"),
            Ticket("T-3", "渠道", "商品坏了"),
        ]
        queue = analyze_tickets(tickets, FlakyBackend())
        items = queue["items"]
        self.assertEqual(len(items), 3)
        self.assertIn("回复草稿失败", items[0]["error"])
        self.assertIn("回复草稿生成失败", " ".join(items[0]["review_flags"]))
        self.assertEqual(items[0]["analysis"]["category"], "商品质量")
        self.assertIn("分析调用失败", items[1]["error"])
        self.assertEqual(items[1]["reply_draft"], "")
        self.assertEqual(items[2]["reply_draft"], "草稿")
        self.assertEqual(items[2]["usage"]["input_tokens"], 14)
        # 有一条失败导致整体 token 汇总未知，避免把缺失用量误算为 0。
        self.assertIsNone(queue["meta"]["token_usage"]["input_tokens"])

    def test_eval_rule_baseline(self) -> None:
        cases = load_eval_cases(self.eval_path)
        self.assertEqual(len(cases), 24)
        report = evaluate_cases(cases, RuleBasedBackend(), dataset_name="eval_tickets.xlsx")
        self.assertEqual(report["total"], 24)
        self.assertEqual(report["category"]["correct"], 24)
        self.assertEqual(report["requested_action"]["correct"], 24)
        self.assertEqual(report["order_id"]["correct"], 24)
        self.assertEqual(report["call_errors"], 0)
        self.assertEqual(report["mismatches"], [])
        self.assertEqual(report["flagged"]["count"], 4)
        self.assertIn("不代表真实 LLM", report["note"])


if __name__ == "__main__":
    unittest.main()
