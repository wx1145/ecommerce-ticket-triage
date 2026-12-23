"""测试辅助：提供一个可写的工作目录。

默认使用 TemporaryDirectory；在受限沙箱中可通过环境变量
TICKET_TRIAGE_TEST_TMP 指向一个预先创建好的可写目录，测试文件直接写入其中。
"""

from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


@contextmanager
def workspace() -> Iterator[Path]:
    env_dir = os.environ.get("TICKET_TRIAGE_TEST_TMP")
    if env_dir:
        base = Path(env_dir)
        base.mkdir(parents=True, exist_ok=True)
        yield base
        return
    with tempfile.TemporaryDirectory(prefix="ticket-triage-", ignore_cleanup_errors=True) as tmp:
        yield Path(tmp)
