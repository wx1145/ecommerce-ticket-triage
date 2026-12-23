"""提示词模板加载与渲染。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .constants import DEFAULT_PROMPT_VERSIONS
from .models import Ticket
from .paths import DEFAULT_POLICY_PATH, PROMPTS_DIR

_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")


class PromptError(ValueError):
    """提示词模板缺失、占位符缺失或渲染失败。"""


def load_text(path: Path) -> str:
    path = Path(path)
    if not path.is_file():
        raise PromptError(f"找不到文件：{path}")
    return path.read_text(encoding="utf-8")


def render_template(template: str, values: dict[str, Any]) -> str:
    """一次性替换 {{name}} 占位符。

    采用一次性 re.sub，而不是逐项 str.replace：这样插入的用户文本中即使含有
    ``{{...}}`` 也不会被二次渲染，也避免模板残留未替换的占位符。
    """
    used: set[str] = set()

    def repl(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            raise PromptError(f"提示词模板缺少占位符值：{key}")
        used.add(key)
        return str(values[key])

    rendered = _PLACEHOLDER.sub(repl, template)
    unused = set(values) - used
    if unused:
        raise PromptError(f"提示词模板没有使用这些占位符值：{', '.join(sorted(unused))}")
    return rendered


def load_prompt_part(stage: str, part: str, version: str) -> str:
    filename = f"{version}_{part}.md"
    return load_text(PROMPTS_DIR / filename)


def resolve_prompt_versions(versions: dict[str, str] | None = None) -> dict[str, str]:
    merged = dict(DEFAULT_PROMPT_VERSIONS)
    if versions:
        merged.update(versions)
    return merged


def load_prompt_bundle(versions: dict[str, str] | None = None) -> dict[str, dict[str, str]]:
    versions = resolve_prompt_versions(versions)
    bundle: dict[str, dict[str, str]] = {}
    for stage, version in versions.items():
        if stage not in ("analyze", "reply"):
            raise PromptError(f"未知提示词阶段：{stage}")
        bundle[stage] = {
            "version": version,
            "system": load_prompt_part(stage, "system", version),
            "user": load_prompt_part(stage, "user", version),
        }
    return bundle


def _message_json(text: str) -> str:
    return json.dumps(text or "", ensure_ascii=False)


def build_analyze_messages(
    ticket: Ticket,
    bundle: dict[str, dict[str, str]],
) -> list[dict[str, str]]:
    stage = bundle["analyze"]
    user = render_template(
        stage["user"],
        {
            "ticket_id": ticket.ticket_id,
            "channel": ticket.channel or "（未提供）",
            "provided_order_id": ticket.provided_order_id or "",
            "customer_message_json": _message_json(ticket.message),
        },
    )
    return [
        {"role": "system", "content": stage["system"]},
        {"role": "user", "content": user},
    ]


def build_reply_messages(
    ticket: Ticket,
    analysis: dict[str, Any],
    bundle: dict[str, dict[str, str]],
    policy_text: str,
) -> list[dict[str, str]]:
    stage = bundle["reply"]
    system = render_template(stage["system"], {"policy": policy_text.strip()})
    user = render_template(
        stage["user"],
        {
            "ticket_id": ticket.ticket_id,
            "channel": ticket.channel or "（未提供）",
            "provided_order_id": ticket.provided_order_id or "",
            "customer_message_json": _message_json(ticket.message),
            "analysis_json": json.dumps(analysis, ensure_ascii=False, indent=2),
        },
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
