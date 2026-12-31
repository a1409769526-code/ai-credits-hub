"""测试包：保证项目根目录在 sys.path 中，并静默全局日志。"""

import logging
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

logging.getLogger("aich").setLevel(logging.CRITICAL)
