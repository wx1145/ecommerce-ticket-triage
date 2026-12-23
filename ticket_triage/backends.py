"""分析后端：真实 LLM（OpenAI 兼容）与离线规则演示。"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from .models import Ticket
from .prompts import (
    build_analyze_messages,
    build_reply_messages,
)
from .providers import ChatResult
from .signals import (
    extract_order_ids,
    find_high_risk_terms,
    find_injection_patterns,
    find_urgent_terms,
    normalize_order_id,
)


class OutputParseError(ValueError):
    """LLM 输出无法解析成约定结构。"""


def _strip_code_fence(text: str) -> str:
    stripped = text.strip()
    lines = stripped.splitlines()
    if lines and lines[0].strip().startswith("```"):
        lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return stripped


def parse_json_object(text: str) -> dict[str, Any]:
    """从模型输出中解析 JSON 对象，容忍 Markdown 代码块和前后少量说明文字。"""
    if not isinstance(text, str) or not text.strip():
        raise OutputParseError("模型输出为空")
    candidate = _strip_code_fence(text)
    data: Any = None
    try:
        data = json.loads(candidate)
    except json.JSONDecodeError:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start != -1 and end > start:
            try:
                data = json.loads(candidate[start:end + 1])
            except json.JSONDecodeError as exc:
                raise OutputParseError("模型输出不是合法 JSON") from exc
    if not isinstance(data, dict):
        raise OutputParseError("模型输出的 JSON 顶层不是对象")
    return data


def clean_reply_text(text: str) -> str:
    """清理回复草稿外围的代码块、'回复：' 前缀。"""
    cleaned = _strip_code_fence(text or "")
    for prefix in ("回复草稿：", "回复草稿:", "回复：", "回复:"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix):].strip()
            break
    return cleaned.strip()


def _usage_from_result(result: ChatResult) -> dict[str, Any]:
    return {
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "latency_ms": result.latency_ms,
        "model": result.model,
    }


def _merge_usage(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    def add(a: Any, b: Any) -> Any:
        if a is None or b is None:
            return None
        return a + b

    return {
        "input_tokens": add(first.get("input_tokens"), second.get("input_tokens")),
        "output_tokens": add(first.get("output_tokens"), second.get("output_tokens")),
        "latency_ms": round(float(first.get("latency_ms") or 0) + float(second.get("latency_ms") or 0), 1),
        "model": first.get("model") or second.get("model") or "",
    }


class LLMBackend:
    """真实 LLM 后端：两段调用（分析 -> 回复草稿），带 JSON 解析重试一次。"""

    name = "openai-compatible"

    def __init__(
        self,
        client: Any,
        bundle: dict[str, dict[str, str]],
        policy_text: str,
        *,
        temperature: float = 0.2,
        parse_retries: int = 1,
    ) -> None:
        self.client = client
        self.bundle = bundle
        self.policy_text = policy_text
        self.temperature = temperature
        self.parse_retries = max(0, parse_retries)
        self.model = str(getattr(client, "model", "") or bundle.get("analyze", {}).get("version", ""))
        self.prompt_versions = {
            stage: bundle[stage]["version"] for stage in ("analyze", "reply") if stage in bundle
        }

    def analyze_ticket(self, ticket: Ticket) -> tuple[dict[str, Any], dict[str, Any]]:
        messages = build_analyze_messages(ticket, self.bundle)
        result = self.client.chat(messages, temperature=self.temperature, json_mode=True)
        usage = _usage_from_result(result)
        try:
            raw = parse_json_object(result.content)
        except OutputParseError:
            if self.parse_retries <= 0:
                raise
            retry_messages = messages + [
                {"role": "assistant", "content": result.content[:4000]},
                {
                    "role": "user",
                    "content": "你上一次的输出不是合法 JSON。请只输出一个符合要求的 JSON 对象，不要 Markdown 代码块，也不要任何解释。",
                },
            ]
            retry = self.client.chat(retry_messages, temperature=0.0, json_mode=True)
            usage = _merge_usage(usage, _usage_from_result(retry))
            raw = parse_json_object(retry.content)
        return raw, usage

    def draft_reply(self, ticket: Ticket, analysis: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        messages = build_reply_messages(ticket, analysis, self.bundle, self.policy_text)
        result = self.client.chat(messages, temperature=self.temperature, json_mode=False)
        return clean_reply_text(result.content), _usage_from_result(result)


# ---------------------------------------------------------------------------
# 离线规则演示后端（不调用大模型，不是 LLM 效果基线）
# ---------------------------------------------------------------------------

_CATEGORY_RULES: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = (
    ("发票", tuple(re.compile(p) for p in (r"发票", r"开票", r"税号", r"抬头"))),
    (
        "物流配送",
        tuple(
            re.compile(p)
            for p in (
                r"物流", r"快递", r"发货", r"配送", r"派送", r"签收", r"丢件",
                r"运输", r"运单", r"驿站", r"没收到", r"收货",
            )
        ),
    ),
    (
        "商品质量",
        tuple(
            re.compile(p)
            for p in (
                r"质量", r"坏了?", r"裂", r"破损", r"碎了", r"故障", r"充不进",
                r"不工作", r"异味", r"掉色", r"过期", r"变质", r"过敏", r"发霉",
                r"瑕疵", r"有问题",
            )
        ),
    ),
    (
        "价格优惠",
        tuple(
            re.compile(p)
            for p in (
                r"降价", r"差价", r"优惠券", r"满减", r"满\s*\d+\s*减\s*\d+",
                r"折扣", r"活动", r"贵了", r"便宜",
            )
        ),
    ),
    (
        "退换货",
        tuple(
            re.compile(p)
            for p in (
                r"退货", r"换货", r"退换", r"无理由", r"尺码", r"不合适",
                r"不喜欢", r"偏小", r"偏大", r"换大", r"换小", r"换一(?:码|个|件|双|台)",
            )
        ),
    ),
)

_ACTION_PATTERNS: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = (
    ("退货退款", tuple(re.compile(p) for p in (r"退货退款", r"退款退货", r"退货并退款"))),
    ("退款", tuple(re.compile(p) for p in (r"退款", r"退钱", r"退费", r"退差价", r"补差价", r"仅退款"))),
    ("退货", tuple(re.compile(p) for p in (r"退货",))),
    ("换货", tuple(re.compile(p) for p in (r"换货", r"换大", r"换小", r"换一(?:码|个|件|双|台)", r"更换"))),
    ("补发", tuple(re.compile(p) for p in (r"补发", r"漏发", r"少发"))),
    ("维修", tuple(re.compile(p) for p in (r"维修", r"修理", r"保修"))),
    ("开票", tuple(re.compile(p) for p in (r"开票", r"重开", r"发票"))),
    ("其他", tuple(re.compile(p) for p in (r"改地址", r"修改地址", r"改收货"))),
    (
        "咨询",
        tuple(
            re.compile(p)
            for p in (
                r"咨询", r"请问", r"想问", r"问一下", r"怎么", r"如何", r"为什么", r"为何",
                r"能否", r"能不能", r"可以吗", r"有没有", r"查一下", r"查询", r"核实", r"帮我查",
            )
        ),
    ),
)

_PRODUCT_PATTERNS = (
    re.compile(r"收到(?:的)?([^，,。；;！!？?\s]{1,12}?)(?:有|出现|外壳|扶手|过期|变质|破损|坏|质量|少了|漏)"),
    re.compile(r"买的([^，,。；;！!？?\s]{1,10}?)(?:尺码|偏大|偏小|用了|坏了|破|掉色|异味|充不进|，|,)"),
)


def _rule_category(text: str) -> str:
    for category, patterns in _CATEGORY_RULES:
        if any(pattern.search(text) for pattern in patterns):
            return category
    return "其他"


def _rule_action(text: str, category: str) -> str:
    if re.search(r"退货", text) and re.search(r"退款|退钱", text):
        return "退货退款"
    for action, patterns in _ACTION_PATTERNS:
        if any(pattern.search(text) for pattern in patterns):
            return action
    if category == "其他" and not re.search(r"[?？]", text):
        return "其他"
    return "无法判断"


def _rule_priority(text: str, category: str, action: str) -> str:
    if find_high_risk_terms(text) or find_urgent_terms(text):
        return "高"
    if action in ("退款", "退货", "换货", "补发", "维修", "开票", "退货退款") and action != "咨询":
        return "中"
    if category in ("商品质量", "物流配送", "价格优惠"):
        return "中"
    return "低"


def _rule_product(text: str) -> str:
    for pattern in _PRODUCT_PATTERNS:
        match = pattern.search(text)
        if match:
            value = match.group(1).strip("的 ")
            if value and value not in ("商品", "产品", "东西"):
                return value
    return ""


def _summarize(text: str, limit: int = 50) -> str:
    compact = " ".join((text or "").split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1] + "…"


class RuleBasedBackend:
    """关键词规则版演示后端：让项目无需 API Key 也能完整跑通流程。

    它只用于演示/测试和作为回归基线，**不代表真实 LLM 的分类效果**。
    """

    name = "demo-rules"
    model = "rules-v1"
    prompt_versions: dict[str, str] = {}

    def analyze_ticket(self, ticket: Ticket) -> tuple[dict[str, Any], dict[str, Any]]:
        started = time.perf_counter()
        text = ticket.message
        ids = extract_order_ids(text)
        provided = normalize_order_id(ticket.provided_order_id)
        order_id = ids[0] if ids else provided
        injection = bool(find_injection_patterns(text))

        if injection:
            analysis = {
                "category": "其他",
                "priority": "高",
                "order_id": order_id,
                "product": "",
                "issue_summary": "消息包含疑似越权/提示注入指令，需人工核对原文",
                "requested_action": "无法判断",
                "confidence": None,
            }
        else:
            category = _rule_category(text)
            action = _rule_action(text, category)
            analysis = {
                "category": category,
                "priority": _rule_priority(text, category, action),
                "order_id": order_id,
                "product": _rule_product(text),
                "issue_summary": _summarize(text),
                "requested_action": action,
                "confidence": None,
            }
        usage = {
            "input_tokens": None,
            "output_tokens": None,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            "model": self.model,
        }
        return analysis, usage

    def draft_reply(self, ticket: Ticket, analysis: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        started = time.perf_counter()
        text = self._draft_reply(ticket, analysis)
        usage = {
            "input_tokens": None,
            "output_tokens": None,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            "model": self.model,
        }
        return text, usage

    def _draft_reply(self, ticket: Ticket, analysis: dict[str, Any]) -> str:
        if find_injection_patterns(ticket.message):
            return "您好，已收到您的反馈。为保护您的订单信息，本工单已转交人工专员优先核实，请稍候。"

        category = analysis.get("category", "其他")
        action = analysis.get("requested_action", "无法判断")
        order_id = normalize_order_id(str(analysis.get("order_id", "")))
        about = f"关于订单 {order_id} 的" if order_id else "关于您反馈的"
        missing_order = "" if order_id else "请补充订单号，以便我们准确核实。"
        opening = f"您好，已收到订单 {order_id} 的反馈。" if order_id else "您好，已收到您的反馈。"
        request_ack = (
            f"您提出的{action}诉求已记录，将按平台规则核实处理。"
            if action not in ("咨询", "无法判断", "其他")
            else ""
        )
        high_risk = find_high_risk_terms(ticket.message)
        risk_ack = "如涉及健康或安全问题，我们会优先转交人工核实，请保留商品和包装。" if high_risk else ""

        if category == "物流配送":
            if action == "补发":
                return (
                    f"您好，{about}物流异常，我们会先核实物流记录，再按平台规则处理补发申请，"
                    f"请保留商品包装和快递面单。{missing_order}"
                )
            return (
                f"您好，{about}物流问题，我们已记录并会尽快核实。{request_ack}"
                f"请保留快递面单和包装，如有破损可拍照反馈。{missing_order}"
            )
        if category == "商品质量":
            return (
                f"您好，很抱歉给您带来不便。{about}商品问题，请上传商品整体、问题部位和包装的"
                f"照片或视频，我们会核实后按平台售后规则处理。{request_ack}{risk_ack}{missing_order}"
            )
        if category == "退换货":
            return (
                f"您好，{about}退换货申请，请确认商品、配件和包装是否齐全；我们会按平台规则核实"
                f"是否符合条件后告知后续步骤。{request_ack}{missing_order}"
            )
        if category == "价格优惠":
            return (
                f"您好，{about}价格问题，优惠活动、差价与退差规则以平台页面和店铺政策为准，"
                f"我们会核实后回复您。{missing_order}"
            )
        if category == "发票":
            return (
                f"您好，{about}开票需求，请提供发票抬头、税号（如适用）和接收邮箱，"
                f"我们会按流程处理。{missing_order}"
            )
        ask = "请补充相关截图以便处理。" if order_id else "请补充订单号或相关截图以便处理。"
        return f"{opening}我们会进一步核实，{ask}{request_ack}"


# 保留一个便于阅读的别名：流水线只依赖 analyze_ticket / draft_reply 两个方法。
AnalysisBackend = LLMBackend | RuleBasedBackend
