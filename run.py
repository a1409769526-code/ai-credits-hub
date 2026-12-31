#!/usr/bin/env python3
"""便捷入口：可在任意工作目录运行 ``python3 /path/to/ai-credits-hub/run.py [子命令]``。

与 ``python3 -m app`` 等价，但不要求当前目录是项目根目录，适合写进 cron / 任务计划程序。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
