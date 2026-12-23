from __future__ import annotations

import unittest
from pathlib import Path

from ticket_triage.backends import (
    LLMBackend,
    OutputParseError,
    clean_reply_text,
    parse_json_object,
)
from ticket_triage.models import Ticket
from ticket_triage.paths import DEFAULT_POLICY_PATH
from ticket_triage.prompts import load_prompt_bundle, load_text
from ticket_triage.providers import ChatResult


class FakeClient:
    def __init__(self, responses: list[object]) -> None:
        self.model = "fake-model"
        self.responses = list(responses)
        self.calls: list[dict] = []

    def chat(self, messages, *, temperature=0.2, json_mode=False):
        self.calls.append({"messages": messages, "temperature": temperature, "json_mode": json_mode})
        if not self.responses:
            raise AssertionError("FakeClient 没有更多响应")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class ParsingTests(unittest.TestCase):
    def test_parse_json_object_variants(self) -> None:
        self.assertEqual(parse_json_object('{"a": 1}'), {"a": 1})
        self.assertEqual(parse_json_object('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(parse_json_object('说明文字 {"a": 1} 结束'), {"a": 1})
        with self.assertRaises(OutputParseError):
            parse_json_object("[1, 2, 3]")
        with self.assertRaises(OutputParseError):
            parse_json_object("not json")

    def test_clean_reply_text(self) -> None:
        self.assertEqual(clean_reply_text("```\n回复：您好，会尽快核实。\n```"), "您好，会尽快核实。")
        self.assertEqual(clean_reply_text("  您好  "), "您好")


class LLMBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self.bundle = load_prompt_bundle()
        self.policy = load_text(DEFAULT_POLICY_PATH)
        self.ticket = Ticket("T-1", "电商平台", "商品坏了，订单号 ORD-2026-1001，申请换货", "")

    def test_analyze_and_draft_reply_use_prompt_bundle(self) -> None:
        analysis_json = (
            '{"category":"商品质量","priority":"中","order_id":"ORD-2026-1001",'
            '"product":"","issue_summary":"商品损坏","requested_action":"换货","confidence":0.82}'
        )
        client = FakeClient(
            [
                ChatResult(analysis_json, 100, 50, 12.5, "fake-model"),
                ChatResult("回复：您好，请上传照片，我们会核实后按平台规则处理。", 80, 30, 10.0, "fake-model"),
            ]
        )
        backend = LLMBackend(client, self.bundle, self.policy, temperature=0.2)
        raw, usage = backend.analyze_ticket(self.ticket)
        self.assertEqual(raw["category"], "商品质量")
        self.assertEqual(usage["input_tokens"], 100)
        self.assertEqual(usage["output_tokens"], 50)
        self.assertEqual(usage["latency_ms"], 12.5)
        self.assertEqual(backend.prompt_versions, {"analyze": "analyze_v1", "reply": "reply_v1"})

        reply, reply_usage = backend.draft_reply(self.ticket, raw)
        self.assertEqual(reply, "您好，请上传照片，我们会核实后按平台规则处理。")
        self.assertEqual(reply_usage["input_tokens"], 80)
        self.assertEqual(len(client.calls), 2)
        self.assertTrue(client.calls[0]["json_mode"])
        self.assertFalse(client.calls[1]["json_mode"])
        self.assertIn("示例占位", client.calls[1]["messages"][0]["content"])

    def test_parse_retry_once(self) -> None:
        client = FakeClient(
            [
                ChatResult("这不是 JSON", 10, 2, 3.0, "fake-model"),
                ChatResult('{"category":"物流配送","priority":"高","order_id":"","product":"",'
                           '"issue_summary":"测试","requested_action":"咨询","confidence":0.5}',
                           12, 8, 4.0, "fake-model"),
            ]
        )
        backend = LLMBackend(client, self.bundle, self.policy, parse_retries=1)
        raw, usage = backend.analyze_ticket(self.ticket)
        self.assertEqual(raw["category"], "物流配送")
        self.assertEqual(usage["input_tokens"], 22)
        self.assertEqual(usage["output_tokens"], 10)
        self.assertEqual(usage["latency_ms"], 7.0)
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(client.calls[1]["temperature"], 0.0)

    def test_parse_failure_raises(self) -> None:
        client = FakeClient([ChatResult("bad", 1, 1, 1.0, "m"), ChatResult("still bad", 1, 1, 1.0, "m")])
        backend = LLMBackend(client, self.bundle, self.policy, parse_retries=1)
        with self.assertRaises(OutputParseError):
            backend.analyze_ticket(self.ticket)


if __name__ == "__main__":
    unittest.main()
