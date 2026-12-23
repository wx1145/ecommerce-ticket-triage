"""One small real API request. Never log credentials or raw error bodies."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import time
from urllib import error, parse, request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ticket_triage.config import LLMSettings, load_dotenv
from ticket_triage.providers import OpenAICompatibleClient


def main():
    load_dotenv()
    settings = LLMSettings.from_env()
    if not settings.is_configured:
        print("配置未完整：请在本地填写 API Key、接口地址和模型名。")
        return 1
    address = parse.urlsplit(settings.base_url)
    if address.scheme != "https" or address.hostname != "api.deepseek.com" or address.username or address.password:
        print("本次检查仅允许 DeepSeek 官方 HTTPS 地址，请核对 LLM_API_BASE。")
        return 1
    if settings.model != "deepseek-flash":
        print("请核对 LLM_MODEL，本次预期使用 deepseek-flash。")
        return 1
    payload = {
        "model": settings.model,
        "messages": [{"role": "user", "content": "请只回复：连接正常"}],
        "max_tokens": 128,
        "stream": False,
        "thinking": {"type": "disabled"},
    }
    record = {
        "started_at": datetime.now(timezone(timedelta(hours=9))).isoformat(),
        "purpose": "API connectivity only; not a business quality evaluation",
        "provider": "DeepSeek",
        "requested_model": settings.model,
        "request": payload,
        "attempts": 1,
        "estimated_cost": None,
        "cost_note": "尚未核对计价，未计算费用。",
    }
    req = request.Request(
        OpenAICompatibleClient._build_endpoint(settings.base_url),
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + settings.api_key},
        method="POST",
    )
    started = time.perf_counter()
    try:
        with request.urlopen(req, timeout=45) as response:
            record["http_status"] = response.status
            data = json.loads(response.read().decode("utf-8"))
        record["returned_model"] = data.get("model")
        choice = data["choices"][0]
        content = choice["message"].get("content", "")
        record["response"] = content
        record["finish_reason"] = choice.get("finish_reason")
        record["expected_reply_matched"] = content.strip() == "连接正常"
        usage = data.get("usage") or {}
        record["usage"] = {key: usage.get(key) for key in (
            "prompt_tokens", "completion_tokens", "total_tokens",
            "prompt_cache_hit_tokens", "prompt_cache_miss_tokens",
        )}
        record["connection_ok"] = True
    except error.HTTPError as exc:
        record.update(connection_ok=False, http_status=exc.code, error_type="HTTPError")
        exc.close()
    except Exception as exc:
        # Exception messages and remote bodies may contain sensitive information.
        record.update(connection_ok=False, error_type=type(exc).__name__)
    record["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
    output = ROOT / "output/connection-checks"
    output.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone(timedelta(hours=9))).strftime("%Y%m%d-%H%M%S-%f")
    target = output / (stamp + ".json")
    target.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(record, ensure_ascii=False, indent=2))
    print("记录文件：" + str(target))
    return 0 if record["connection_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
