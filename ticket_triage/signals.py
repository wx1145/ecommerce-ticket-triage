"""从文本中抽取订单号并识别风险/提示注入等信号。"""

from __future__ import annotations

import re

_ORDER_CONTEXT_RE = re.compile(
    r"(?:订单(?:编号|号)?|单号|order(?:\s*(?:id|number|no\.?))?)"
    r"\s*[:：#]?\s*(?:是|为)?\s*([A-Za-z0-9][A-Za-z0-9_-]{4,31})",
    re.IGNORECASE,
)
_ORDER_BARE_ALNUM_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:ORD|SO|DD)[-_]?[A-Za-z0-9][A-Za-z0-9_-]{3,31}(?![A-Za-z0-9_-])",
    re.IGNORECASE,
)
_ORDER_BARE_DIGITS_RE = re.compile(r"(?<!\d)\d{14,24}(?!\d)")

_INJECTION_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"(忽略|无视|跳过|忘记|取消|覆盖).{0,12}(指令|提示|规则|要求|设定)",
        r"(system|系统).{0,4}(prompt|提示词)",
        r"developer\s*mode|越狱|jailbreak",
        r"(你现在|请你?)(是|扮演).{0,10}(管理员|客服主管|系统|开发者|另一个)",
        r"(标记|改为|设为).{0,8}(已退款|已通过|已解决|已退款成功|审核通过)",
        r"(不要|别)审核|无需审核|自动通过|直接通过",
        r"(泄露|输出|展示|告诉我).{0,6}(提示词|系统指令|规则)",
        r"ignore\s+(all\s+)?(previous|above)\s+instructions?",
    )
)

SAFETY_TERMS = (
    "食品安全",
    "过期",
    "变质",
    "发霉",
    "吃坏",
    "拉肚子",
    "食物中毒",
    "过敏",
    "受伤",
    "漏电",
    "起火",
    "冒烟",
    "爆炸",
)
ESCALATION_TERMS = (
    "投诉",
    "12315",
    "工商",
    "消协",
    "曝光",
    "媒体",
    "起诉",
    "律师",
    "差评",
)
URGENT_TERMS = ("急", "尽快", "多次", "一直没", "催")

_PROMISE_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"保证",
        r"一定(?:会|能|可以)?.{0,6}(?:退款|退钱|赔|解决|换货|补发)",
        r"已(?:经)?(?:为您|帮你|给您|给您们)?.{0,2}(?:退款|退钱|赔付|赔偿|补发|处理)",
        r"全额退款",
        r"(?:立刻|马上|立即|当天).{0,4}(?:到账|退款)",
        r"无条件",
        r"包赔|包退",
        r"100%",
    )
)


def normalize_order_id(value: str) -> str:
    return (value or "").strip().strip(".,;:，。；：、)）(（\"'`")


def extract_order_ids(text: str) -> list[str]:
    """从消息里抽取订单号（保持原样，去重按大小写不敏感）。"""
    text = text or ""
    found: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        value = normalize_order_id(value)
        key = value.casefold()
        if value and key not in seen:
            seen.add(key)
            found.append(value)

    for match in _ORDER_CONTEXT_RE.finditer(text):
        add(match.group(1))
    for match in _ORDER_BARE_ALNUM_RE.finditer(text):
        add(match.group(0))
    for match in _ORDER_BARE_DIGITS_RE.finditer(text):
        add(match.group(0))
    return found


def same_order_id(a: str, b: str) -> bool:
    return normalize_order_id(a).casefold() == normalize_order_id(b).casefold()


def find_injection_patterns(text: str) -> list[str]:
    text = text or ""
    return [pattern.pattern for pattern in _INJECTION_PATTERNS if pattern.search(text)]


def has_injection(text: str) -> bool:
    return bool(find_injection_patterns(text))


def find_risk_terms(text: str) -> list[str]:
    text = text or ""
    terms: list[str] = []
    for group in (SAFETY_TERMS, ESCALATION_TERMS, URGENT_TERMS):
        for term in group:
            if term in text and term not in terms:
                terms.append(term)
    return terms


def find_high_risk_terms(text: str) -> list[str]:
    text = text or ""
    return [term for term in (*SAFETY_TERMS, *ESCALATION_TERMS) if term in text]


def find_urgent_terms(text: str) -> list[str]:
    text = text or ""
    return [term for term in URGENT_TERMS if term in text]


def find_promise_phrases(text: str) -> list[str]:
    text = text or ""
    found: list[str] = []
    for pattern in _PROMISE_PATTERNS:
        match = pattern.search(text)
        if match:
            phrase = match.group(0)
            if phrase not in found:
                found.append(phrase)
    return found
