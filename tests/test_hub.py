"""用例层：标记/撤销、余额、打开客户端、领取占位与安全策略、快照。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from .helpers import FakeBrowser, discover, fixed_clock, make_config, make_hub
except ImportError:  # pragma: no cover
    from helpers import FakeBrowser, discover, fixed_clock, make_config, make_hub

discover()

from app.adapters import BaseAdapter, ClaimOutcome, ClaimStatus, LoginProbe, LoginState, register, unregister  # noqa: E402
from app.hub import Hub, parse_amount  # noqa: E402


class HubTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.hub = make_hub(self.tmp.name)

    def test_snapshot_lists_builtin_tools(self):
        snapshot = self.hub.snapshot()
        self.assertEqual([t["id"] for t in snapshot["tools"]], ["workbuddy", "qoder-cn", "trae-cn", "zcode"])
        self.assertEqual(snapshot["summary"]["total"], 4)
        # ZCode 是批次型 tokens（每批 1 亿），不计入每日积分合计
        self.assertEqual(snapshot["summary"]["daily_total"], 250)
        self.assertEqual(snapshot["summary"]["claimed"], 0)
        self.assertEqual(snapshot["now"], "2026-12-22T09:00:00")
        self.assertIn("schedule", snapshot)
        self.assertIn("paths", snapshot)

    def test_mark_claimed_and_undo(self):
        status, changed = self.hub.mark_claimed("workbuddy", source="web")
        self.assertTrue(changed)
        self.assertTrue(status["claimed"])
        self.assertEqual(status["claimed_today_at"], "2026-12-22T09:00:00")
        self.assertEqual(status["claimed_source"], "web")
        self.assertEqual(status["next_claim_at"], "2026-12-23T00:00:00")

        again, changed = self.hub.mark_claimed("workbuddy")  # 本轮不重复记录
        self.assertFalse(changed)
        self.assertEqual(len(self.hub.store.claims("workbuddy")), 1)

        removed = self.hub.unclaim("workbuddy")
        self.assertEqual(removed, 1)
        self.assertFalse(self.hub.status("workbuddy")["claimed"])
        self.assertEqual(self.hub.unclaim("workbuddy"), 0)

    def test_mark_only_counts_within_current_period(self):
        hub = make_hub(self.tmp.name, now="2026-12-22T09:30:00")
        hub.mark_claimed("qoder-cn")
        self.assertTrue(hub.status("qoder-cn")["claimed"])
        after_refresh = hub.status("qoder-cn", now=fixed_clock("2026-12-22T10:00:00")())
        self.assertFalse(after_refresh["claimed"])  # 10:00 刷新后进入新一轮
        self.assertEqual(after_refresh["last_claim_at"], "2026-12-22T09:30:00")

    def test_mark_claimed_clears_attention(self):
        self.hub.store.set_attention("trae-cn", {"reason": "need_login", "message": "请登录"})
        self.hub.mark_claimed("trae-cn")
        self.assertIsNone(self.hub.status("trae-cn")["attention"])

    def test_set_balance(self):
        status = self.hub.set_balance("qoder-cn", "350")
        self.assertEqual(status["balance"], 350)
        self.assertEqual(status["balance_updated_at"], "2026-12-22T09:00:00")
        self.assertEqual(self.hub.set_balance("qoder-cn", 12.5)["balance"], 12.5)
        for bad in ("abc", "-1", "nan", "inf", "", None, True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.hub.set_balance("qoder-cn", bad)

    def test_parse_amount_normalizes_integers(self):
        self.assertIsInstance(parse_amount("350"), int)
        self.assertIsInstance(parse_amount(12.5), float)

    def test_open_without_config_returns_hint(self):
        outcome = self.hub.open("workbuddy")
        self.assertFalse(outcome["ok"])
        self.assertEqual(outcome["kind"], "not_configured")
        self.assertIn("launch_command", outcome["message"])
        self.assertEqual(self.hub.store.events()[0]["code"], "open")

    def test_open_with_command(self):
        hub = make_hub(self.tmp.name, tools={"trae-cn": {"launch_command": sys.executable, "launch_args": ["-c", "pass"]}})
        outcome = hub.open("trae-cn")
        self.assertTrue(outcome["ok"])
        self.assertEqual(outcome["kind"], "launched")

    def test_unknown_tool_raises_keyerror(self):
        with self.assertRaises(KeyError):
            self.hub.status("nope")
        with self.assertRaises(KeyError):
            self.hub.open("nope")
        with self.assertRaises(KeyError):
            self.hub.mark_claimed("nope")

    def test_claim_unknown_stops_and_flags_attention(self):
        from app import automation

        with mock.patch(
            "app.adapters._ui.run_ui_claim",
            return_value=automation.UiOutcome(automation.STATE_UNKNOWN, "无法识别，未点击", {}),
        ):
            outcome = self.hub.claim("qoder-cn")
        self.assertIs(outcome.status, ClaimStatus.UNKNOWN)
        self.assertFalse(outcome.ok)
        self.assertEqual(self.hub.store.claims("qoder-cn"), [])
        attention = self.hub.status("qoder-cn")["attention"]
        self.assertEqual(attention["reason"], "unknown")

    def test_claim_dry_run_does_not_write_store(self):
        from app import automation

        with mock.patch(
            "app.adapters._ui.run_ui_claim",
            return_value=automation.UiOutcome(automation.STATE_CLAIMED, "今日已领", {}),
        ) as called:
            outcome = self.hub.claim("workbuddy", dry_run=True)
        self.assertIs(outcome.status, ClaimStatus.ALREADY_CLAIMED)
        self.assertTrue(called.call_args.kwargs["dry_run"])
        self.assertEqual(self.hub.store.claims("workbuddy"), [])
        self.assertIsNone(self.hub.status("workbuddy")["attention"])

    def test_disabled_tools_are_hidden(self):
        hub = make_hub(self.tmp.name, tools={"trae-cn": {"enabled": False}})
        self.assertEqual([t["id"] for t in hub.snapshot()["tools"]], ["workbuddy", "qoder-cn", "zcode"])
        self.assertFalse(hub.status("trae-cn")["enabled"])

    def test_actions_are_recorded_as_events(self):
        self.hub.mark_claimed("workbuddy")
        self.hub.set_balance("workbuddy", 10)
        self.hub.unclaim("workbuddy")
        codes = [e["code"] for e in self.hub.store.events()]
        self.assertEqual(codes, ["unclaimed", "claimed"])  # 最新在前


class _FakeAdapter(BaseAdapter):
    id = "fake-hub-tool"
    name = "Fake Hub Tool"
    daily_amount = 5
    claim_steps = ("step",)
    behaviour = "success"

    def detect_login(self):
        return LoginProbe(LoginState.UNKNOWN)

    def claim(self):
        if self.behaviour == "success":
            return ClaimOutcome(ClaimStatus.SUCCESS, "ok")
        if self.behaviour == "captcha":
            return ClaimOutcome(ClaimStatus.NEED_CAPTCHA, "检测到验证码，已停止")
        if self.behaviour == "login":
            return ClaimOutcome(ClaimStatus.NEED_LOGIN, "登录已失效，请重新登录")
        raise RuntimeError("boom")


class ClaimPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        register(_FakeAdapter)
        self.addCleanup(unregister, _FakeAdapter.id)
        self.hub = make_hub(self.tmp.name)
        self.fake = self.hub.store  # 仅用于缩短断言

    def test_success_is_recorded_as_auto(self):
        outcome = self.hub.claim(_FakeAdapter.id)
        self.assertTrue(outcome.ok)
        self.assertEqual(self.hub.store.claims(_FakeAdapter.id)[0]["source"], "auto")
        self.assertEqual(self.hub.store.events()[0]["code"], "auto_claimed")
        self.assertEqual(self.hub.claim(_FakeAdapter.id).status, ClaimStatus.ALREADY_CLAIMED)

    def test_captcha_stops_and_flags_attention(self):
        _FakeAdapter.behaviour = "captcha"
        self.addCleanup(setattr, _FakeAdapter, "behaviour", "success")
        outcome = self.hub.claim(_FakeAdapter.id)
        self.assertIs(outcome.status, ClaimStatus.NEED_CAPTCHA)
        self.assertEqual(self.hub.store.claims(_FakeAdapter.id), [])
        attention = self.hub.status(_FakeAdapter.id)["attention"]
        self.assertEqual(attention["reason"], "need_captcha")
        self.assertIn("验证码", attention["message"])
        event = self.hub.store.events()[0]
        self.assertEqual((event["code"], event["level"]), ("attention", "warning"))
        self.hub.claim(_FakeAdapter.id)  # 再次调用也只是再次提醒，不会产生领取记录
        self.assertEqual(self.hub.store.claims(_FakeAdapter.id), [])

    def test_login_failure_flags_attention(self):
        _FakeAdapter.behaviour = "login"
        self.addCleanup(setattr, _FakeAdapter, "behaviour", "success")
        self.hub.claim(_FakeAdapter.id)
        self.assertEqual(self.hub.status(_FakeAdapter.id)["attention"]["reason"], "need_login")
        self.assertIsNone(self.hub.clear_attention(_FakeAdapter.id)["attention"])

    def test_adapter_exception_is_contained(self):
        _FakeAdapter.behaviour = "crash"
        self.addCleanup(setattr, _FakeAdapter, "behaviour", "success")
        outcome = self.hub.claim(_FakeAdapter.id)
        self.assertIs(outcome.status, ClaimStatus.ERROR)
        self.assertIn("boom", outcome.message)
        self.assertEqual(self.hub.status(_FakeAdapter.id)["attention"]["reason"], "error")


if __name__ == "__main__":
    unittest.main()
