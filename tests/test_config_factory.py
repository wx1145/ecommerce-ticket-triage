from __future__ import annotations

import os
import unittest
import uuid
from pathlib import Path
from unittest import mock

from tests.support import workspace
from ticket_triage.backend_factory import BackendConfigError, build_backend
from ticket_triage.backends import LLMBackend, RuleBasedBackend
from ticket_triage.config import ConfigError, LLMSettings, estimate_cost, load_dotenv


class ConfigTests(unittest.TestCase):
    def test_load_dotenv_does_not_override_existing(self) -> None:
        with workspace() as tmp:
            env_file = Path(tmp) / f"test-{uuid.uuid4().hex[:8]}.env"
            env_file.write_text(
                "# comment\nexport A_TEST=from-file\nB_TEST='quoted value'\nC_TEST=plain\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"A_TEST": "from-env"}, clear=True):
                load_dotenv(env_file)
                self.assertEqual(os.environ["A_TEST"], "from-env")
                self.assertEqual(os.environ["B_TEST"], "quoted value")
                self.assertEqual(os.environ["C_TEST"], "plain")

    def test_settings_and_cost(self) -> None:
        env = {
            "LLM_API_KEY": "sk-x",
            "LLM_API_BASE": "https://example.test/v1",
            "LLM_MODEL": "test-model",
            "LLM_JSON_MODE": "1",
            "LLM_MAX_TOKENS": "512",
            "LLM_INPUT_PRICE_PER_1M": "2",
            "LLM_OUTPUT_PRICE_PER_1M": "8",
            "LLM_PRICE_CURRENCY": "USD",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            settings = LLMSettings.from_env()
        self.assertTrue(settings.is_configured)
        self.assertTrue(settings.json_mode)
        self.assertEqual(settings.max_tokens, 512)
        self.assertAlmostEqual(estimate_cost(1_000_000, 500_000, settings), 6.0)
        self.assertAlmostEqual(estimate_cost(100, 50, settings), 0.0006)

    def test_invalid_settings_raise(self) -> None:
        with mock.patch.dict(os.environ, {"LLM_TIMEOUT_SECONDS": "abc"}, clear=True):
            with self.assertRaises(ConfigError):
                LLMSettings.from_env()

    def test_estimate_cost_missing_prices(self) -> None:
        settings = LLMSettings()
        self.assertIsNone(estimate_cost(100, 100, settings))
        self.assertIsNone(estimate_cost(None, 100, settings))


class BackendFactoryTests(unittest.TestCase):
    def test_auto_without_settings_falls_back_to_rules(self) -> None:
        backend, warnings = build_backend("auto", settings=LLMSettings())
        self.assertIsInstance(backend, RuleBasedBackend)
        self.assertTrue(warnings)

    def test_mock_is_forced_rules(self) -> None:
        backend, warnings = build_backend("mock")
        self.assertIsInstance(backend, RuleBasedBackend)
        self.assertEqual(warnings, [])

    def test_openai_without_settings_raises(self) -> None:
        with self.assertRaises(BackendConfigError):
            build_backend("openai", settings=LLMSettings())

    def test_openai_with_settings_builds_backend(self) -> None:
        settings = LLMSettings(api_key="sk-test", base_url="https://example.test/v1", model="test-model")
        backend, warnings = build_backend("openai", settings=settings)
        self.assertIsInstance(backend, LLMBackend)
        self.assertEqual(warnings, [])
        self.assertEqual(backend.model, "test-model")
        self.assertEqual(backend.prompt_versions, {"analyze": "analyze_v1", "reply": "reply_v1"})


if __name__ == "__main__":
    unittest.main()
