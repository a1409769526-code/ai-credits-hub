"""每日定时调度：看板运行期间由一个守护线程周期检查到期提醒。

到点只做三件事——记录提醒事件（看板可见）、写日志、按配置打开看板/客户端/桌面通知；
不会自动登录、不会自动领取、不会绕过验证码。适合笔记本合盖/休眠：唤醒后下一轮检查
会按 catch_up 配置补发错过的提醒。不常开着看板时可改用系统定时器调用
``python3 -m app schedule --run``（见 README「调度说明」）。
"""
from __future__ import annotations

import threading
from typing import Callable

from .hub import Hub, Reminder


class Scheduler(threading.Thread):
    def __init__(
        self,
        hub: Hub,
        interval: float | None = None,
        on_fire: Callable[[list[Reminder]], None] | None = None,
    ):
        super().__init__(name="aich-scheduler", daemon=True)
        self.hub = hub
        self.interval = interval if interval is not None else max(1, int(hub.config.schedule.get("tick_seconds", 30)))
        self.on_fire = on_fire
        self._stop = threading.Event()

    def run(self) -> None:
        self.hub.log.info("调度线程已启动：每 %s 秒检查一次到期提醒（只提醒，不自动领取）", self.interval)
        # 启动后稍等再检查：让“启动即打开看板”的动作先完成，避免重复开标签页
        if self._stop.wait(min(2.0, self.interval)):
            return
        while True:
            self._tick()
            if self._stop.wait(self.interval):
                return

    def _tick(self) -> None:
        try:
            fired = self.hub.check_and_remind()
        except Exception:  # 单次调度失败只记录日志，线程继续运行
            self.hub.log.exception("调度检查失败")
            return
        if fired and self.on_fire:
            self.on_fire(fired)

    def stop(self) -> None:
        self._stop.set()
