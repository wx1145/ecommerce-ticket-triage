"""重新生成 data/sample_tickets.xlsx 与 data/eval_tickets.xlsx。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ticket_triage.paths import DEFAULT_DATA_DIR  # noqa: E402
from ticket_triage.sample_data import generate_all  # noqa: E402


def main() -> int:
    sample_path, eval_path = generate_all(DEFAULT_DATA_DIR)
    print(f"已生成演示输入：{sample_path}")
    print(f"已生成评测集：{eval_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
