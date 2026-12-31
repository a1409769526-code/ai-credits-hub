"""调度：到期判断、每轮只提醒一次、补提醒、到点动作、调度线程。"""
from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    from .helpers import discover, fixed_clock, make_hub
except ImportError:  # pragma: no cover
    from helpers import discover, fixed_clock, make_hub

discover()

from app.hub import Hub  # noqa: E402
from app.scheduler import Scheduler  # noqa: E402

NOW = fixed_clock("2026-12-22T10:05:00")()
ALL = ["qoder-cn", "trae-cn", "workbuddy"]


def _ids(reminders):
    return sorted(r.tool_id for r in reminders)


def _at(iso):
    return fixed_clock(iso)()


def _wait_for(path: Path, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if path.exists():
            return True
        time.sleep(0.02)
    return False


class ReminderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)

    def test_not_due_before_remind_time(self):
        hub = make_hub(self.tmp.name, now="2026-12-22T10:04:59")
        self.assertEqual(hub.check_and_remind(), [])

    def test_due_at_remind_time_for_all_unclaimed_tools(self):
        hub = make_hub(self.tmp.name, now="2026-12-22T10:05:00")
        due = hub.due_reminders()
        self.assertEqual(_ids(due), ALL)
        self.assertTrue(all(r.kind == "claim" for r in due))
        self.assertEqual(hub.store.events(), [])  # due_reminders 只计算，不执行动作
        self.assertEqual(hub.browser.opened, [])

    def test_fires_once_per_period(self):
        hub = make_hub(self.tmp.name, now="2026-12-22T10:05:00")
        fired = hub.check_and_remind()
        self.assertEqual(len(fired), 3)
        self.assertEqual({e["code"] for e in hub.store.events()}, {"reminder_claim"})
        self.assertEqual(hub.check_and_remind(), [])  # 同一轮不重复
        self.assertEqual(hub.check_and_remind(now=_at("2026-12-22T18:00:00")), [])
        self.assertEqual(len(hub.store.events()), 3)

    def test_next_day_is_due_again(self):
        hub = make_hub(self.tmp.name, now="2026-12-22T10:05:00")
        hub.check_and_remind()
        self.assertEqual(len(hub.check_and_remind(now=_at("2026-12-23T10:05:00"))), 3)

    def test_claimed_tools_are_skipped(self):
        hub = make_hub(self.tmp.name, now="2026-12-22T09:00:00")
        hub.mark_claimed("workbuddy")
        self.assertEqual(_ids(hub.check_and_remind(now=NOW)), ["qoder-cn", "trae-cn"])

    def test_per_tool_remind_time_override(self):
        hub = make_hub(self.tmp.name, now="2026-12-22T09:00:00", schedule={"remind_per_tool": {"workbuddy": "09:00"}})
        # workbuddy 到 09:00 的专属提醒；qoder-cn 上一轮（12-21 10:05）的提醒已错过 → catch_up 立即补发
        self.assertEqual(_ids(hub.check_and_remind()), ["qoder-cn", "workbuddy"])
        self.assertEqual(_ids(hub.check_and_remind(now=NOW)), ["qoder-cn", "trae-cn"])  # 10:00 后 qoder 进入新一轮

    def test_remind_time_before_refresh_time_falls_inside_period(self):
        hub = make_hub(self.tmp.name, now="2026-12-22T08:59:00", schedule={"remind_per_tool": {"qoder-cn": "09:00"}})
        self.assertEqual(hub.check_and_remind(), [])  # 周期从 12-21 10:00 开始，09:00 的提醒落在 12-22 09:00
        self.assertEqual(_ids(hub.check_and_remind(now=_at("2026-12-22T09:00:00"))), ["qoder-cn"])

    def test_disabled_schedule_never_fires(self):
        hub = make_hub(self.tmp.name, now="2026-12-22T10:05:00", schedule={"enabled": False})
        self.assertEqual(hub.check_and_remind(), [])
        info = hub.schedule_info()
        self.assertFalse(info["enabled"])
        self.assertTrue(all(item["next_reminder_at"] is None for item in info["items"]))

    def test_catch_up_true_fires_late(self):
        hub = make_hub(self.tmp.name, now="2026-12-22T15:00:00")
        self.assertEqual(len(hub.check_and_remind()), 3)

    def test_catch_up_false_respects_grace_window(self):
        options = {"schedule": {"catch_up": False, "grace_minutes": 60}}
        hub = make_hub(self.tmp.name, now="2026-12-22T11:00:00", **options)
        self.assertEqual(len(hub.check_and_remind()), 3)  # 宽限期内
        hub = make_hub(self.tmp.name, now="2026-12-22T12:00:01", **options)
        self.assertEqual(hub.check_and_remind(), [])  # 超过宽限期则放弃本轮

    def test_empty_remind_at_disables_claim_reminders(self):
        hub = make_hub(self.tmp.name, now="2026-12-22T23:00:00", schedule={"remind_at": ""})
        self.assertEqual(hub.check_and_remind(), [])
        self.assertTrue(all(item["remind_at"] is None for item in hub.schedule_info()["items"]))

    def test_fire_actions_open_dashboard_once_and_notify(self):
        marker = self.tmp_path / "notified.txt"
        hub = make_hub(
            self.tmp.name,
            now="2026-12-22T10:05:00",
            schedule={"notify_command": [sys.executable, "-c", f"open(r'{marker}', 'w').write('{{tool}}')"]},
        )
        hub.dashboard_url = "http://127.0.0.1:8765/"
        hub.check_and_remind()
        self.assertEqual(hub.browser.opened, ["http://127.0.0.1:8765/"])  # 三条提醒只打开一次看板
        self.assertTrue(_wait_for(marker))
        self.assertIn(marker.read_text(encoding="utf-8"), ALL)  # 占位符被替换为工具 ID

    def test_notify_command_string_form_and_failure_are_tolerated(self):
        marker = self.tmp_path / "notified.txt"
        hub = make_hub(
            self.tmp.name,
            now="2026-12-22T10:05:00",
            schedule={"notify_command": f"{sys.executable} -c \"open(r'{marker}', 'w').write('{{name}}')\"", "open_dashboard": False},
        )
        hub.check_and_remind()
        self.assertTrue(_wait_for(marker))
        self.assertEqual(hub.browser.opened, [])
        hub = make_hub(self.tmp_path / "second", now="2026-12-22T10:05:00", schedule={"notify_command": "definitely-missing-binary-xyz"})
        self.assertEqual(len(hub.check_and_remind()), 3)  # 通知命令失败不影响提醒本身

    def test_fire_can_open_clients(self):
        marker = self.tmp_path / "client.txt"
        hub = make_hub(
            self.tmp.name,
            now="2026-12-22T10:05:00",
            schedule={"open_clients": True, "open_dashboard": False},
            tools={"workbuddy": {"launch_command": sys.executable, "launch_args": ["-c", f"open(r'{marker}', 'w').write('x')"]}},
        )
        hub.check_and_remind()
        self.assertTrue(_wait_for(marker))

    def test_browser_suppressed_after_startup(self):
        hub = make_hub(self.tmp.name, now="2026-12-22T10:05:00")
        hub.dashboard_url = "http://127.0.0.1:8765/"
        hub.suppress_browser_for(60)
        hub.check_and_remind()
        self.assertEqual(hub.browser.opened, [])
        self.assertEqual(len(hub.store.events()), 3)  # 提醒事件仍然记录

    def test_dashboard_url_from_config_when_not_serving(self):
        hub = make_hub(self.tmp.name, now="2026-12-22T10:05:00")
        hub.check_and_remind()
        self.assertEqual(hub.browser.opened, ["http://127.0.0.1:8765/"])

    def test_expiry_reminder_fires_once_per_claim(self):
        hub = make_hub(self.tmp.name, now="2026-12-21T09:00:00", tools={"workbuddy": {"expiry_days": 1}})
        hub.mark_claimed("workbuddy")
        def expiry_only(fired):
            return [r.tool_id for r in fired if r.kind == "expiry"]

        # 过期时间 12-22 09:00，提前 24 小时 → 12-21 09:00 起进入提醒窗口
        self.assertEqual(expiry_only(hub.check_and_remind(now=_at("2026-12-21T10:00:00"))), ["workbuddy"])
        self.assertEqual(expiry_only(hub.check_and_remind(now=_at("2026-12-21T12:00:00"))), [])  # 同一笔领取只提醒一次
        self.assertEqual(expiry_only(hub.check_and_remind(now=_at("2026-12-22T09:30:00"))), [])  # 已过期不再提醒

    def test_schedule_info(self):
        hub = make_hub(self.tmp.name, now="2026-12-22T09:00:00")
        info = hub.schedule_info()
        self.assertEqual([item["remind_at"] for item in info["items"]], ["10:05"] * 3 + ["批次开始"])  # zcode：批次开始即提醒
        next_at = {item["id"]: item["next_reminder_at"] for item in info["items"]}
        self.assertEqual(next_at["workbuddy"], "2026-12-22T10:05:00")
        self.assertEqual(next_at["trae-cn"], "2026-12-22T10:05:00")
        self.assertEqual(next_at["qoder-cn"], "2026-12-22T09:00:00")  # 上一轮提醒已错过 → 记为“现在”补发
        self.assertIsNone(next_at["zcode"])  # 周二不在 Weekend Build 时段：本轮不提醒
        self.assertTrue(info["enabled"])
        self.assertFalse(info["notify_command_configured"])
        self.assertFalse(info["open_clients"])
        late = make_hub(self.tmp.name, now="2026-12-22T15:00:00").schedule_info()
        daily = [item for item in late["items"] if item["id"] != "zcode"]
        self.assertTrue(all(item["next_reminder_at"] == "2026-12-22T15:00:00" for item in daily))  # 错过的提醒记为“现在”补发
        after_claim = make_hub(self.tmp_path / "claimed", now="2026-12-22T09:00:00")
        after_claim.mark_claimed("qoder-cn")
        item = next(i for i in after_claim.schedule_info()["items"] if i["id"] == "qoder-cn")
        self.assertEqual(item["next_reminder_at"], "2026-12-22T10:05:00")  # 已领 → 跳过本轮，提醒下一轮（10:00 刷新后）


class SchedulerThreadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.hub = make_hub(self.tmp.name)

    def _run_until(self, scheduler, calls, count):
        scheduler.start()
        deadline = time.time() + 5
        while len(calls) < count and time.time() < deadline:
            time.sleep(0.01)
        scheduler.stop()
        scheduler.join(timeout=5)
        self.assertFalse(scheduler.is_alive())

    def test_thread_ticks_until_stopped(self):
        calls = []
        with mock.patch.object(Hub, "check_and_remind", side_effect=lambda now=None: calls.append(now) or []):
            self._run_until(Scheduler(self.hub, interval=0.02), calls, 3)
        self.assertGreaterEqual(len(calls), 3)

    def test_thread_keeps_running_after_errors(self):
        calls = []

        def flaky(now=None):
            calls.append(now)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return []

        with mock.patch.object(Hub, "check_and_remind", side_effect=flaky):
            self._run_until(Scheduler(self.hub, interval=0.02), calls, 3)
        self.assertGreaterEqual(len(calls), 3)

    def test_on_fire_callback(self):
        fired = threading.Event()
        with mock.patch.object(Hub, "check_and_remind", return_value=[mock.Mock()]):
            scheduler = Scheduler(self.hub, interval=0.02, on_fire=lambda items: fired.set())
            scheduler.start()
            try:
                self.assertTrue(fired.wait(5))
            finally:
                scheduler.stop()
                scheduler.join(timeout=5)

    def test_default_interval_from_config(self):
        self.assertEqual(Scheduler(self.hub).interval, 30)
        hub = make_hub(self.tmp.name, schedule={"tick_seconds": 0})
        self.assertEqual(Scheduler(hub).interval, 1)


if __name__ == "__main__":
    unittest.main()
