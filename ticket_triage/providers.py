"""OpenAI 兼容 Chat Completions 客户端（仅用标准库）。"""

from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any


class LLMError(RuntimeError):
    """LLM 接口调用失败（网络、鉴权、响应格式等）。"""


@dataclass
class ChatResult:
    content: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: float = 0.0
    model: str = ""


class OpenAICompatibleClient:
    """最小可用的 OpenAI Chat Completions 兼容客户端。

    - 只用标准库 urllib，方便在受限网络/内网部署。
    - 对 HTTP 408/429/5xx 和连接错误做有限重试。
    - 支持可选 response_format=json_object（由供应商兼容性决定）。
    """

    RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        timeout_seconds: float = 60.0,
        max_retries: int = 2,
        json_mode: bool = False,
        max_tokens: int | None = None,
        thinking_mode: str | None = None,
    ) -> None:
        if not api_key.strip():
            raise ValueError("LLM_API_KEY 不能为空")
        if not base_url.strip():
            raise ValueError("LLM_API_BASE 不能为空")
        if not model.strip():
            raise ValueError("LLM_MODEL 不能为空")
        if thinking_mode not in (None, "enabled", "disabled"):
            raise ValueError("thinking_mode 只能为 enabled、disabled 或 None")
        self.api_key = api_key.strip()
        self.model = model.strip()
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.json_mode = json_mode
        self.max_tokens = max_tokens
        self.thinking_mode = thinking_mode
        self.endpoint = self._build_endpoint(base_url)

    @staticmethod
    def _build_endpoint(base_url: str) -> str:
        base = base_url.strip().rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return base + "/chat/completions"

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.2,
        json_mode: bool = False,
    ) -> ChatResult:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        if self.json_mode and json_mode:
            payload["response_format"] = {"type": "json_object"}
        if self.max_tokens is not None:
            payload["max_tokens"] = self.max_tokens
        if self.thinking_mode is not None:
            payload["thinking"] = {"type": self.thinking_mode}

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "User-Agent": "ecommerce-ticket-triage/0.1",
        }

        last_error: str | None = None
        for attempt in range(self.max_retries + 1):
            request = urllib.request.Request(
                self.endpoint, data=body, headers=headers, method="POST"
            )
            started = time.perf_counter()
            try:
                with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                    raw = response.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as exc:
                detail = self._read_http_error(exc)
                last_error = f"LLM 接口返回 HTTP {exc.code}：{detail}"
                if exc.code in self.RETRYABLE_STATUS and attempt < self.max_retries:
                    time.sleep(min(8.0, 1.0 * (2 ** attempt)))
                    continue
                raise LLMError(last_error) from exc
            except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
                last_error = f"无法连接 LLM 接口：{exc}"
                if attempt < self.max_retries:
                    time.sleep(min(8.0, 1.0 * (2 ** attempt)))
                    continue
                raise LLMError(last_error) from exc

            latency_ms = round((time.perf_counter() - started) * 1000, 1)
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise LLMError("LLM 接口返回的内容不是合法 JSON") from exc
            if not isinstance(data, dict):
                raise LLMError("LLM 接口响应的顶层不是 JSON 对象")

            choices = data.get("choices")
            if not isinstance(choices, list) or not choices:
                raise LLMError("LLM 接口响应缺少 choices")
            first = choices[0] if isinstance(choices[0], dict) else {}
            message = first.get("message") if isinstance(first.get("message"), dict) else {}
            content = self._extract_content(message.get("content"))
            if not content:
                raise LLMError("LLM 返回了空内容")

            usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
            input_tokens = self._coerce_tokens(usage.get("prompt_tokens", usage.get("input_tokens")))
            output_tokens = self._coerce_tokens(
                usage.get("completion_tokens", usage.get("output_tokens"))
            )
            return ChatResult(
                content=content,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                latency_ms=latency_ms,
                model=str(data.get("model") or self.model),
            )

        raise LLMError(last_error or "LLM 调用失败")

    @staticmethod
    def _read_http_error(exc: urllib.error.HTTPError) -> str:
        try:
            text = exc.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - 错误详情读取失败不应吞掉原始 HTTP 错误
            text = ""
        text = " ".join(text.split())
        return text[:400] or (exc.reason or "无响应内容")

    @staticmethod
    def _extract_content(content: Any) -> str:
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict) and isinstance(item.get("text"), str):
                    parts.append(item["text"])
            return "".join(parts).strip()
        return ""

    @staticmethod
    def _coerce_tokens(value: Any) -> int | None:
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return None
