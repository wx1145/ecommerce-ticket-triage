"""模型输出校验、人工编辑校验与人工复核标记。"""

from __future__ import annotations

from typing import Any

from .constants import (
    ACTION_ALIASES,
    ACTIONS,
    CATEGORIES,
    CATEGORY_ALIASES,
    EDITABLE_FIELDS,
    LOW_CONFIDENCE_THRESHOLD,
    MAX_FIELD_LENGTHS,
    PRIORITIES,
    PRIORITY_ALIASES,
)
from .models import Ticket
from .signals import (
    extract_order_ids,
    find_high_risk_terms,
    find_injection_patterns,
    find_promise_phrases,
    normalize_order_id,
    same_order_id,
)


class ReviewFieldError(ValueError):
    """人工审核字段不合法。"""


def blank_analysis() -> dict[str, Any]:
    return {
        "category": "其他",
        "priority": "中",
        "order_id": "",
        "product": "",
        "issue_summary": "",
        "requested_action": "无法判断",
        "confidence": None,
    }


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return ""
    return str(value).strip()


def _truncate(value: str, field: str) -> str:
    limit = MAX_FIELD_LENGTHS.get(field)
    if limit is not None and len(value) > limit:
        return value[:limit]
    return value


def coerce_analysis(raw: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """把模型输出整理成固定 schema，并返回需要人工留意的问题列表。

    这里不丢弃有问题的结果：尽量给出可用的保底值，同时产生 issue，让审核台
    能展示并让人工决定。这样批量分析不会因单条异常输出崩溃。
    """
    issues: list[dict[str, Any]] = []
    if not isinstance(raw, dict):
        return blank_analysis(), [{"field": "raw", "message": "分析结果不是 JSON 对象，已留空待人工填写"}]

    category_raw = _clean_text(raw.get("category"))
    category = CATEGORY_ALIASES.get(category_raw)
    if category is None:
        category = "其他"
        issues.append({"field": "category", "message": f"分类字段无法识别（{category_raw or '空'}），已归为“其他”"})

    priority_raw = _clean_text(raw.get("priority"))
    priority = PRIORITY_ALIASES.get(priority_raw)
    if priority is None:
        priority = "中"
        issues.append({"field": "priority", "message": f"优先级无法识别（{priority_raw or '空'}），已按“中”处理"})

    action_raw = _clean_text(raw.get("requested_action"))
    action = ACTION_ALIASES.get(action_raw)
    if action is None:
        action = "无法判断"
        issues.append({"field": "requested_action", "message": f"诉求字段无法识别（{action_raw or '空'}），已标为“无法判断”"})

    order_id = normalize_order_id(_clean_text(raw.get("order_id")))
    product = _clean_text(raw.get("product"))
    issue_summary = _clean_text(raw.get("issue_summary"))
    if not issue_summary:
        issues.append({"field": "issue_summary", "message": "问题摘要为空"})

    confidence_raw = raw.get("confidence")
    confidence: float | None
    if confidence_raw is None or confidence_raw == "":
        confidence = None
    elif isinstance(confidence_raw, bool):
        confidence = None
        issues.append({"field": "confidence", "message": "置信度不是数字，已留空"})
    else:
        try:
            confidence = float(confidence_raw)
        except (TypeError, ValueError):
            confidence = None
            issues.append({"field": "confidence", "message": "置信度不是数字，已留空"})
        else:
            if not 0.0 <= confidence <= 1.0:
                issues.append({"field": "confidence", "message": "置信度超出 0-1，已截断"})
                confidence = max(0.0, min(1.0, confidence))
            confidence = round(confidence, 3)

    analysis = {
        "category": category,
        "priority": priority,
        "order_id": _truncate(order_id, "order_id"),
        "product": _truncate(product, "product"),
        "issue_summary": _truncate(issue_summary, "issue_summary"),
        "requested_action": action,
        "confidence": confidence,
    }
    return analysis, issues


def validate_human_fields(
    fields: dict[str, Any],
    base: dict[str, Any],
) -> dict[str, Any]:
    """校验并合并人工修改字段；返回新的 final 字段集合。

    base 可以是当前分析字段合并 reply_draft。人工必须选择合法枚举，不能被
    前端绕过写入任意类别。
    """
    merged = {key: base.get(key, "") for key in EDITABLE_FIELDS}
    merged["priority"] = base.get("priority", "中")
    merged["category"] = base.get("category", "其他")
    merged["requested_action"] = base.get("requested_action", "无法判断")
    for key in EDITABLE_FIELDS:
        if key in fields:
            merged[key] = fields[key]

    if merged["category"] not in CATEGORIES:
        raise ReviewFieldError(f"无效分类：{merged['category']!r}")
    if merged["priority"] not in PRIORITIES:
        raise ReviewFieldError(f"无效优先级：{merged['priority']!r}")
    if merged["requested_action"] not in ACTIONS:
        raise ReviewFieldError(f"无效诉求：{merged['requested_action']!r}")

    for key in ("order_id", "product", "issue_summary", "reply_draft"):
        value = merged.get(key)
        if value is None:
            value = ""
        if not isinstance(value, str):
            value = str(value)
        merged[key] = _truncate(value.strip(), key)
    merged["requested_action"] = str(merged["requested_action"]).strip()
    return merged


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def build_review_flags(
    ticket: Ticket,
    analysis: dict[str, Any],
    reply: str,
    *,
    extra_issues: list[dict[str, Any]] | None = None,
    message_truncated: bool = False,
) -> list[str]:
    """基于规则的人工复核标记；不替代人工审核。"""
    flags: list[str] = []
    for issue in extra_issues or []:
        message = issue.get("message") if isinstance(issue, dict) else str(issue)
        if message:
            flags.append(str(message))
    if message_truncated:
        flags.append("用户消息过长已截断，请核对原始消息")

    injection_hits = find_injection_patterns(ticket.message)
    if injection_hits:
        flags.append("疑似提示注入/越权指令，已标记人工核对")

    high_risk = find_high_risk_terms(ticket.message)
    if high_risk:
        flags.append("含高风险关键词：" + "、".join(high_risk))
        if analysis.get("priority") != "高":
            flags.append("优先级可能被低估：高风险工单建议按“高”复核")

    order_id = normalize_order_id(str(analysis.get("order_id", "")))
    message_ids = extract_order_ids(ticket.message)
    provided = normalize_order_id(ticket.provided_order_id)
    message_has_order = any(same_order_id(order_id, value) for value in message_ids)
    provided_has_order = bool(provided) and same_order_id(order_id, provided)

    if not order_id:
        flags.append("缺少订单号，请人工补充或确认")
    else:
        if not (message_has_order or provided_has_order):
            flags.append("订单号未在用户消息或提供的订单号中出现，请核对")
        if provided and not provided_has_order:
            flags.append("订单号与输入中提供的订单号不一致")
        if provided and message_ids and not any(same_order_id(provided, value) for value in message_ids):
            flags.append("输入提供的订单号与消息中的订单号不一致")
        if len(message_ids) > 1:
            flags.append("消息中含多个订单号，请确认使用哪一个")

    if analysis.get("requested_action") == "无法判断":
        flags.append("诉求未明确，请人工确认")

    confidence = analysis.get("confidence")
    if isinstance(confidence, (int, float)) and not isinstance(confidence, bool):
        if confidence < LOW_CONFIDENCE_THRESHOLD:
            flags.append(f"低置信度（{confidence:.2f}），请重点核对")

    if not str(reply or "").strip():
        flags.append("回复草稿为空")
    else:
        promises = find_promise_phrases(reply)
        if promises:
            flags.append("回复草稿含疑似承诺性措辞：" + "、".join(promises[:4]) + "（请核对）")

    return _dedupe(flags)
