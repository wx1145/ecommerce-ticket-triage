"""python -m ticket_triage 入口。"""

from __future__ import annotations

import sys


def _run() -> int:
    try:
        from .cli import main
    except ModuleNotFoundError as exc:
        if (exc.name or "").split(".")[0] in ("openpyxl", "et_xmlfile"):
            print(
                "缺少依赖 openpyxl。请先运行：python -m pip install -r requirements.txt",
                file=sys.stderr,
            )
            return 1
        raise
    return main()


if __name__ == "__main__":
    sys.exit(_run())
