"""根据 --provider 构造分析后端。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .backends import LLMBackend, RuleBasedBackend
from .config import LLMSettings
from .paths import DEFAULT_POLICY_PATH
from .prompts import load_prompt_bundle, load_text
from .providers import OpenAICompatibleClient


class BackendConfigError(RuntimeError):
    """后端配置缺失或不合法。"""


def build_backend(
    provider: str = "auto",
    *,
    settings: LLMSettings | None = None,
    policy_path: Path | str = DEFAULT_POLICY_PATH,
    prompt_versions: dict[str, str] | None = None,
    parse_retries: int = 1,
) -> tuple[Any, list[str]]:
    """返回 (backend, warnings)。

    auto: 配齐 LLM_API_KEY / LLM_API_BASE / LLM_MODEL 时走真实 LLM，否则回退规则演示。
    mock: 强制规则演示（不调用大模型）。
    openai: 强制 OpenAI 兼容接口，缺配置直接报错。
    """
    provider = (provider or "auto").strip().lower()
    notes: list[str] = []
    if provider == "mock":
        return RuleBasedBackend(), notes

    if provider == "auto":
        settings = settings or LLMSettings.from_env()
        if not settings.is_configured:
            notes.append(
                "未检测到完整 LLM 配置（LLM_API_KEY / LLM_API_BASE / LLM_MODEL），"
                "使用规则演示模式；结果不代表大模型效果。"
            )
            return RuleBasedBackend(), notes
        provider = "openai"
    elif provider in ("llm", "openai-compatible", "openai_compatible"):
        provider = "openai"

    if provider != "openai":
        raise BackendConfigError(f"未知 provider：{provider!r}（可用：auto / mock / openai）")

    settings = settings or LLMSettings.from_env()
    if not settings.is_configured:
        raise BackendConfigError(
            "使用 --provider openai 需要配置 LLM_API_KEY、LLM_API_BASE、LLM_MODEL；"
            "可复制 .env.example 为 .env 后填写。"
        )
    bundle = load_prompt_bundle(prompt_versions)
    policy_text = load_text(Path(policy_path))
    client = OpenAICompatibleClient(
        api_key=settings.api_key,
        base_url=settings.base_url,
        model=settings.model,
        timeout_seconds=settings.timeout_seconds,
        max_retries=settings.max_retries,
        json_mode=settings.json_mode,
        max_tokens=settings.max_tokens,
    )
    backend = LLMBackend(
        client,
        bundle,
        policy_text,
        temperature=settings.temperature,
        parse_retries=parse_retries,
    )
    return backend, notes
