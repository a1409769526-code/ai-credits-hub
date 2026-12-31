"""测试辅助：临时目录 + 固定时钟 + 假浏览器，构建 Hub。"""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.adapters import discover  # noqa: E402
from app.config import DEFAULTS, Config, deep_merge  # noqa: E402
from app.core import parse_iso  # noqa: E402
from app.hub import Hub  # noqa: E402

# 确保内置适配器已注册（无论测试以何种方式被发现）
discover()


class FakeBrowser:
    """替代 webbrowser.open：记录 URL，永远返回 True。"""

    def __init__(self) -> None:
        self.opened: list[str] = []

    def __call__(self, url: str, *args, **kwargs) -> bool:
        self.opened.append(url)
        return True


def fixed_clock(iso: str):
    moment = parse_iso(iso)
    return lambda: moment


def make_config(tmpdir, **overrides) -> Config:
    data = deep_merge(DEFAULTS, overrides)
    data["data_file"] = str(Path(tmpdir) / "credits.json")
    data["log_file"] = str(Path(tmpdir) / "app.log")
    return Config(data, Path(tmpdir) / "config.json", exists=True)


def make_hub(tmpdir, now: str = "2026-12-22T09:00:00", **overrides) -> Hub:
    return Hub(make_config(tmpdir, **overrides), clock=fixed_clock(now), browser=FakeBrowser())


def freeze_clock(testcase, now: str = "2026-12-22T09:00:00") -> None:
    """冻结 Hub 默认时钟与 ZCode 适配器自身时钟（默认周二 09:00，非 Weekend Build 时段）。

    通过 CLI/Server 入口构造的 Hub 用真实时钟；含 zcode（批次型，行为随星期变化）的用例必须冻结，
    否则结果取决于运行测试的真实日期，还可能读取真实的客户端日志目录。
    """
    from unittest import mock

    from zoneinfo import ZoneInfo

    from app.adapters.zcode import ZcodeAdapter

    aware = parse_iso(now).replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    for patcher in (
        mock.patch("app.hub.now_local", return_value=parse_iso(now)),
        mock.patch.object(ZcodeAdapter, "clock", lambda self: aware),
    ):
        patcher.start()
        testcase.addCleanup(patcher.stop)
