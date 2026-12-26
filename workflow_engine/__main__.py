"""模块入口：`python -m workflow_engine` 等价于 `wf` CLI。"""

from __future__ import annotations

import sys

from workflow_engine.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
