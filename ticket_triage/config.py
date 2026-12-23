"""本地配置：.env 加载、LLM 参数、价格估算。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .paths import PROJECT_ROOT


class ConfigError(ValueError):
    """环境变量或 .env 配置有误。"""


def load_dotenv(path: Path | str | None = None) -> None:
    """加载简单 KEY=VALUE 格式的 .env；不覆盖已存在的环境变量。

    不引入 python-dotenv，保持项目依赖只有 openpyxl。支持：
      KEY=VALUE、export KEY=VALUE、单/双引号包裹、# 注释、空行。
    """
    env_path = Path(path) if path else PROJECT_ROOT / ".env"
    if not env_path.is_file():
        return
    for raw in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key not in os.environ:
            os.environ[key] = value


def _get_float(name: str, default: float | None = None) -> float | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"环境变量 {name} 不是有效数字：{raw!r}") from exc


def _get_int(name: str, default: int | None = None) -> int | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"环境变量 {name} 不是有效整数：{raw!r}") from exc


def _get_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"环境变量 {name} 应为 1/0/true/false：{raw!r}")


@dataclass(frozen=True)
class LLMSettings:
    api_key: str = ""
    base_url: str = ""
    model: str = ""
    timeout_seconds: float = 60.0
    max_retries: int = 2
    temperature: float = 0.2
    json_mode: bool = False
    max_tokens: int | None = None
    input_price_per_1m: float | None = None
    output_price_per_1m: float | None = None
    price_currency: str = "CNY"

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key.strip() and self.base_url.strip() and self.model.strip())

    @classmethod
    def from_env(cls) -> "LLMSettings":
        timeout = _get_float("LLM_TIMEOUT_SECONDS", 60.0)
        retries = _get_int("LLM_MAX_RETRIES", 2)
        temperature = _get_float("LLM_TEMPERATURE", 0.2)
        max_tokens = _get_int("LLM_MAX_TOKENS", None)
        assert timeout is not None and retries is not None and temperature is not None
        if timeout <= 0:
            raise ConfigError("LLM_TIMEOUT_SECONDS 必须大于 0")
        if retries < 0:
            raise ConfigError("LLM_MAX_RETRIES 不能小于 0")
        if max_tokens is not None and max_tokens <= 0:
            raise ConfigError("LLM_MAX_TOKENS 必须大于 0")
        price_in = _get_float("LLM_INPUT_PRICE_PER_1M", None)
        price_out = _get_float("LLM_OUTPUT_PRICE_PER_1M", None)
        if price_in is not None and price_in < 0:
            raise ConfigError("LLM_INPUT_PRICE_PER_1M 不能小于 0")
        if price_out is not None and price_out < 0:
            raise ConfigError("LLM_OUTPUT_PRICE_PER_1M 不能小于 0")
        return cls(
            api_key=os.environ.get("LLM_API_KEY", "").strip(),
            base_url=os.environ.get("LLM_API_BASE", "").strip(),
            model=os.environ.get("LLM_MODEL", "").strip(),
            timeout_seconds=timeout,
            max_retries=retries,
            temperature=temperature,
            json_mode=_get_bool("LLM_JSON_MODE", False),
            max_tokens=max_tokens,
            input_price_per_1m=price_in,
            output_price_per_1m=price_out,
            price_currency=os.environ.get("LLM_PRICE_CURRENCY", "CNY").strip() or "CNY",
        )


def estimate_cost(
    input_tokens: int | None,
    output_tokens: int | None,
    settings: LLMSettings,
) -> float | None:
    """按每百万 tokens 单价估算费用；未同时配置单价或 token 未知时返回 None。"""
    if input_tokens is None or output_tokens is None:
        return None
    if settings.input_price_per_1m is None or settings.output_price_per_1m is None:
        return None
    return (
        input_tokens * settings.input_price_per_1m
        + output_tokens * settings.output_price_per_1m
    ) / 1_000_000
