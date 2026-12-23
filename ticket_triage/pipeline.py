"""批量分析流水线：工单 -> 待审核队列 JSON。"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .config import LLMSettings, estimate_cost
from .models import Ticket, blank_review
from .validation import blank_analysis, build_review_flags, coerce_analysis

ProgressCallback = Callable[[int, int, Ticket], None]


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _safe_error(exc: BaseException) -> str:
    text = " ".join(str(exc).split())
    return f"{type(exc).__name__}: {text[:240]}"


def _sum_tokens(values: list[Any]) -> int | None:
    """只有所有分量都是整数时才求和，避免把缺失用量误当成 0。"""
    if not values:
        return None
    if any(not isinstance(value, int) or isinstance(value, bool) for value in values):
        return None
    return sum(values)


def _join_errors(errors: list[str]) -> str:
    return "；".join(error for error in errors if error)


def analyze_tickets(
    tickets: list[Ticket],
    backend: Any,
    *,
    max_message_chars: int = 3000,
    settings: LLMSettings | None = None,
    extra_meta: dict[str, Any] | None = None,
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """逐条分析工单，返回可直接交给审核台的队列对象。

    单条调用失败不会中断整个批次：该工单会保留为待人工填写状态，并在
    review_flags 与 error 中记录失败信息。
    """
    if max_message_chars <= 0:
        raise ValueError("max_message_chars 必须大于 0")

    items: list[dict[str, Any]] = []
    total = len(tickets)
    for index, original in enumerate(tickets, start=1):
        message_truncated = len(original.message) > max_message_chars
        clipped = original.message[:max_message_chars]
        ticket_for_analysis = Ticket(
            ticket_id=original.ticket_id,
            channel=original.channel,
            message=clipped,
            provided_order_id=original.provided_order_id,
        )

        errors: list[str] = []
        issues: list[dict[str, Any]] = []
        usage_parts: list[dict[str, Any]] = []
        analysis_ok = False

        try:
            raw, usage_analyze = backend.analyze_ticket(ticket_for_analysis)
            usage_parts.append(usage_analyze)
            analysis, issues = coerce_analysis(raw)
            analysis_ok = True
        except Exception as exc:  # noqa: BLE001 - 批量任务必须隔离单条失败
            error = _safe_error(exc)
            errors.append(f"分析调用失败：{error}")
            analysis = blank_analysis()
            issues = [{"field": "analyze", "message": "分析调用失败，所有字段留空待人工填写"}]

        reply = ""
        if analysis_ok:
            try:
                reply, usage_reply = backend.draft_reply(ticket_for_analysis, analysis)
                usage_parts.append(usage_reply)
            except Exception as exc:  # noqa: BLE001 - 回复失败不丢弃分析结果
                error = _safe_error(exc)
                errors.append(f"回复草稿失败：{error}")
                issues.append({"field": "reply_draft", "message": "回复草稿生成失败，请人工填写"})
                reply = ""

        flags = build_review_flags(
            ticket_for_analysis,
            analysis,
            reply,
            extra_issues=issues,
            message_truncated=message_truncated,
        )
        if errors:
            flags.insert(0, "存在模型调用错误，请查看错误信息并人工处理")

        input_tokens = _sum_tokens([part.get("input_tokens") for part in usage_parts]) if usage_parts else None
        output_tokens = _sum_tokens([part.get("output_tokens") for part in usage_parts]) if usage_parts else None
        latencies = [
            part.get("latency_ms")
            for part in usage_parts
            if isinstance(part.get("latency_ms"), (int, float)) and not isinstance(part.get("latency_ms"), bool)
        ]
        item_usage = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "latency_ms": round(sum(latencies), 1) if latencies else None,
        }

        items.append(
            {
                "ticket": original.to_dict(),
                "analysis": analysis,
                "reply_draft": reply,
                "review_flags": flags,
                "message_truncated": message_truncated,
                "usage": item_usage,
                "error": _join_errors(errors),
                "review": blank_review(),
            }
        )
        if progress is not None:
            progress(index, total, original)

    token_inputs = [item["usage"]["input_tokens"] for item in items]
    token_outputs = [item["usage"]["output_tokens"] for item in items]
    total_input = _sum_tokens(token_inputs)
    total_output = _sum_tokens(token_outputs)
    all_latencies = [
        item["usage"]["latency_ms"] for item in items if isinstance(item["usage"]["latency_ms"], (int, float))
    ]
    estimated_cost = None
    if settings is not None:
        estimated_cost = estimate_cost(total_input, total_output, settings)

    meta: dict[str, Any] = {
        "schema_version": 1,
        "created_at": _now_iso(),
        "provider": getattr(backend, "name", type(backend).__name__),
        "model": getattr(backend, "model", ""),
        "prompt_versions": dict(getattr(backend, "prompt_versions", {}) or {}),
        "max_message_chars": max_message_chars,
        "total_tickets": len(items),
        "token_usage": {"input_tokens": total_input, "output_tokens": total_output},
        "estimated_cost": estimated_cost,
        "price_currency": settings.price_currency if settings is not None else "CNY",
        "latency_ms_total": round(sum(all_latencies), 1) if all_latencies else None,
        "latency_ms_avg": round(sum(all_latencies) / len(all_latencies), 1) if all_latencies else None,
    }
    if getattr(backend, "name", "") == "demo-rules":
        meta["note"] = "demo-rules：关键词规则演示，不调用大模型，结果不代表 LLM 效果。"
    if extra_meta:
        meta.update(extra_meta)

    return {"schema_version": 1, "meta": meta, "items": items}


def save_queue(path: Path | str, queue: dict[str, Any]) -> None:
    """原子写入队列 JSON（先写临时文件再替换）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(queue, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(temp, path)


def load_queue(path: Path | str) -> dict[str, Any]:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"找不到队列文件：{path}")
    with path.open("r", encoding="utf-8-sig") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ValueError(f"队列文件格式不正确：{path}")
    for item in data["items"]:
        if not isinstance(item, dict) or not isinstance(item.get("ticket"), dict):
            raise ValueError(f"队列文件条目格式不正确：{path}")
        if not isinstance(item.get("analysis"), dict) or not isinstance(item.get("review"), dict):
            raise ValueError(f"队列文件条目格式不正确：{path}")
    return data
