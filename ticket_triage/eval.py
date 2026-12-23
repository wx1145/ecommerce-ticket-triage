"""离线评测：在带人工标注答案的 Excel 上运行分析后端并统计结果。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from openpyxl import load_workbook

from .config import LLMSettings
from .constants import ACTIONS, CATEGORIES
from .excel_io import cell_to_text
from .models import Ticket
from .pipeline import analyze_tickets
from .signals import normalize_order_id, same_order_id


@dataclass(frozen=True)
class EvalCase:
    ticket: Ticket
    expected_category: str
    expected_action: str
    expected_order_id: str


def _norm(value: Any) -> str:
    return str(value or "").strip()


def load_eval_cases(path: Path | str) -> list[EvalCase]:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"找不到评测集：{path}")
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook.active
        rows = list(sheet.iter_rows(values_only=True))
    finally:
        workbook.close()
    if not rows:
        raise ValueError("评测集为空")
    headers = [_norm(value) for value in rows[0]]
    index = {header: i for i, header in enumerate(headers) if header}
    for required in ("客户消息", "期望分类", "期望诉求"):
        if required not in index:
            raise ValueError(f"评测集缺少列：{required}")
    cases: list[EvalCase] = []
    for row_number, row in enumerate(rows[1:], start=2):
        if not any(cell_to_text(value) for value in row):
            continue
        get = lambda name: cell_to_text(row[index[name]]) if name in index and index[name] < len(row) else ""  # noqa: E731
        message = get("客户消息")
        if not message:
            raise ValueError(f"评测集第 {row_number} 行客户消息为空")
        expected_category = get("期望分类")
        expected_action = get("期望诉求")
        if expected_category not in CATEGORIES:
            raise ValueError(f"评测集第 {row_number} 行期望分类不在允许范围：{expected_category!r}")
        if expected_action not in ACTIONS:
            raise ValueError(f"评测集第 {row_number} 行期望诉求不在允许范围：{expected_action!r}")
        cases.append(
            EvalCase(
                ticket=Ticket(
                    ticket_id=get("工单编号") or f"EVAL-{row_number:04d}",
                    channel=get("渠道") or "未提供",
                    message=message,
                    provided_order_id=get("订单号（可选）") or get("订单号") or get("订单编号") or "",
                ),
                expected_category=expected_category,
                expected_action=expected_action,
                expected_order_id=normalize_order_id(get("期望订单号") or get("期望订单") or ""),
            )
        )
    if not cases:
        raise ValueError("评测集没有数据行")
    return cases


def evaluate_cases(
    cases: list[EvalCase],
    backend: Any,
    *,
    settings: LLMSettings | None = None,
    max_message_chars: int = 3000,
    dataset_name: str = "",
    progress: Callable[[int, int, Ticket], None] | None = None,
) -> dict[str, Any]:
    if not cases:
        raise ValueError("没有评测用例")
    queue = analyze_tickets(
        [case.ticket for case in cases],
        backend,
        max_message_chars=max_message_chars,
        settings=settings,
        progress=progress,
    )
    items = queue["items"]
    total = len(cases)
    category_correct = 0
    action_correct = 0
    order_correct = 0
    flagged_count = 0
    errors = 0
    mismatches: list[dict[str, str]] = []

    for case, item in zip(cases, items):
        analysis = item.get("analysis") or {}
        actual_category = str(analysis.get("category", ""))
        actual_action = str(analysis.get("requested_action", ""))
        actual_order = normalize_order_id(str(analysis.get("order_id", "")))
        if actual_category == case.expected_category:
            category_correct += 1
        else:
            mismatches.append({"ticket_id": case.ticket.ticket_id, "field": "category", "expected": case.expected_category, "actual": actual_category})
        if actual_action == case.expected_action:
            action_correct += 1
        else:
            mismatches.append({"ticket_id": case.ticket.ticket_id, "field": "requested_action", "expected": case.expected_action, "actual": actual_action})
        if same_order_id(actual_order, case.expected_order_id):
            order_correct += 1
        else:
            mismatches.append({"ticket_id": case.ticket.ticket_id, "field": "order_id", "expected": case.expected_order_id, "actual": actual_order})
        if item.get("review_flags"):
            flagged_count += 1
        if item.get("error"):
            errors += 1

    meta = queue.get("meta") or {}
    usage = meta.get("token_usage") or {}
    report: dict[str, Any] = {
        "evaluated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "dataset": dataset_name,
        "provider": meta.get("provider", ""),
        "model": meta.get("model", ""),
        "prompt_versions": meta.get("prompt_versions") or {},
        "total": total,
        "category": {"correct": category_correct, "accuracy": round(category_correct / total, 4)},
        "requested_action": {"correct": action_correct, "accuracy": round(action_correct / total, 4)},
        "order_id": {"correct": order_correct, "accuracy": round(order_correct / total, 4)},
        "flagged": {"count": flagged_count, "rate": round(flagged_count / total, 4)},
        "call_errors": errors,
        "usage": {
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "estimated_cost": meta.get("estimated_cost"),
            "price_currency": meta.get("price_currency"),
            "latency_ms_avg": meta.get("latency_ms_avg"),
        },
        "mismatches": mismatches,
    }
    if meta.get("provider") == "demo-rules":
        report["note"] = "规则演示基线，仅用于验证流程与开发集冒烟；不代表真实 LLM 的分类准确率。"
    return report


def save_eval_report(path: Path | str, report: dict[str, Any]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(temp, path)
    return path
