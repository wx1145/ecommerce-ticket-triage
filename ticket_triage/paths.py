"""项目内固定路径（与当前工作目录无关）。"""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROMPTS_DIR = PROJECT_ROOT / "prompts"
CONFIG_DIR = PROJECT_ROOT / "config"
DEFAULT_POLICY_PATH = CONFIG_DIR / "store_policy.md"
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "output"
WEB_DIR = Path(__file__).resolve().parent / "web"
