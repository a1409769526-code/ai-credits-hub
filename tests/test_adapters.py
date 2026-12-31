"""适配器注册表、内置适配器元数据、安全占位实现、启动器。"""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

try:
    from .helpers import discover  # python3 -m unittest（包模式）
except ImportError:  # pragma: no cover - discover -s tests 模式
    from helpers import discover

discover()

from app import automation  # noqa: E402
from app.adapters import (  # noqa: E402
    AdapterError,
    BaseAdapter,
    ClaimStatus,
    LoginState,
    adapter_ids,
    all_adapters,
    get_adapter,
    load_extra_modules,
    register,
    unregister,
)
from app.adapters import zcode  # noqa: E402
from app import launcher  # noqa: E402

BUILTIN_IDS = ["workbuddy", "qoder-cn", "trae-cn", "zcode"]


def _steps_text(adapter) -> str:
    return " ".join(adapter.claim_steps)


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(adapter_ids(), BUILTIN_IDS)

    def test_builtin_adapters_registered_in_display_order(self):
        self.assertEqual([a.id for a in all_adapters()], BUILTIN_IDS)

    def test_workbuddy_metadata(self):
        adapter = get_adapter("workbuddy")
        self.assertEqual(adapter.daily_amount, 100)
        self.assertIsNone(adapter.refresh_time)
        self.assertIn("Buddy Station", _steps_text(adapter))
        self.assertIn("Claim 100 daily", _steps_text(adapter))
        self.assertIn("左下角", _steps_text(adapter))

    def test_qoder_cn_metadata(self):
        adapter = get_adapter("qoder-cn")
        self.assertEqual(adapter.daily_amount, 100)
        self.assertEqual(adapter.refresh_time, "10:00")
        self.assertIn("Rewards center", _steps_text(adapter))
        self.assertIn("Claim 100 Credits Daily", _steps_text(adapter))
        self.assertIn("10:00", _steps_text(adapter))

    def test_trae_cn_metadata(self):
        adapter = get_adapter("trae-cn")
        self.assertEqual(adapter.daily_amount, 50)
        self.assertIsNone(adapter.refresh_time)
        self.assertIn("Daily Check-in", _steps_text(adapter))
        self.assertIn("右上角", _steps_text(adapter))

    def test_zcode_metadata_and_never_click_safe_claim(self):
        adapter = get_adapter("zcode")
        self.assertEqual(adapter.daily_amount, 100_000_000)
        self.assertIn("Weekend Build", _steps_text(adapter))
        self.assertIn("左下角", _steps_text(adapter))
        self.assertIn("重启 ZCode", _steps_text(adapter))
        self.assertIn("有效期", _steps_text(adapter))
        profile = adapter.ui_profile
        self.assertTrue(profile["calibrated"])
        self.assertEqual(profile["window_classes"], ["zcode"])  # X 只读查询：WM_CLASS="zcode","zcode"
        self.assertEqual(profile["steps"], [])  # 无导航点击：活动卡片由客户端自己在左下角显示
        self.assertIsNone(profile["button"]["region"])  # 没有真实截图样本：不编造按钮坐标
        self.assertEqual(profile["button"]["pixel"], {})  # 不编造像素阈值
        self.assertFalse(profile["allow_claim_click"])  # 两步点击路径未校准：绝不点击
        self.assertTrue(profile["evidence"]["enabled"])  # 已领识别：客户端日志证据
        # 任何 tool_config（含强行校准按钮盒、打开 allow_claim_click）下都不点击、不启动 GUI：
        # UI 巡检始终以只识别模式调用 run_ui_claim
        configs = (
            None,
            {"ui_profile": {"calibrated": True, "allow_claim_click": True, "button": {"region": [0.0, 0.8, 0.3, 1.0]}}},
        )
        with tempfile.TemporaryDirectory() as tmp:
            fake_now = datetime(2026, 12, 26, 17, 0, tzinfo=zcode.ZCODE_TZ)
            would = automation.UiOutcome(automation.STATE_WOULD_CLAIM, "识别为可领取", {"clicked": False})
            with mock.patch.object(zcode.ZcodeAdapter, "clock", lambda self: fake_now), mock.patch(
                "app.adapters._ui.run_ui_claim", return_value=would
            ) as called, mock.patch.object(
                zcode.ZcodeAdapter, "launch", side_effect=AssertionError("不得启动 ZCode GUI")
            ), mock.patch(
                "app.adapters.zcode.read_plan_evidence", return_value={"available": False, "current_batch_claimed": False, "plans": [], "current_batch": {"id": "saturday_00", "label": "周六 00:00 批次", "at": "x"}}
            ):
                for tool_config in configs:
                    for dry_run in (True, False):
                        with self.subTest(tool_config=tool_config, dry_run=dry_run):
                            outcome = adapter.claim(dry_run=dry_run, tool_config={**(tool_config or {}), "ui_profile": {**(tool_config or {}).get("ui_profile", {}), "evidence": {"log_dir": tmp}}}, screenshot_dir=tmp)
                            self.assertTrue(called.call_args.kwargs["dry_run"] is True)  # 只识别
                            self.assertFalse(outcome.detail["clicked"])
                            self.assertEqual(outcome.detail["attempts"], 1)
                            self.assertNotIn(zcode.ACTION_CLICK_ONCE, outcome.detail["planned_action"])
                            if dry_run:
                                self.assertIs(outcome.status, ClaimStatus.WOULD_CLAIM)
                            else:
                                self.assertIs(outcome.status, ClaimStatus.UNKNOWN)  # 可领但点击未校准 → 提示手动领取
                                self.assertTrue(outcome.detail["pending_click_calibration"])

    def test_builtin_adapters_have_ui_claim_layer(self):
        for adapter in all_adapters():
            with self.subTest(adapter=adapter.id):
                desc = adapter.describe()
                self.assertTrue(desc["auto_claim"])
                self.assertFalse(desc["detect_login"])  # detect_login 仍是安全占位，登录预检在 claim 内完成
                self.assertTrue(getattr(adapter, "ui_profile", None))
                self.assertIn("button", adapter.ui_profile)
                self.assertIn("region", adapter.ui_profile["button"])
                # 确认 profile 中坐标全部是相对比例而不是绝对像素
                for step in adapter.ui_profile.get("steps", []):
                    if step.get("action") == "click":
                        self.assertLessEqual(step["x"], 1.0)
                        self.assertLessEqual(step["y"], 1.0)

    def test_ui_adapter_claim_maps_success_when_mocked(self):
        from app import automation

        with mock.patch("app.adapters._ui.run_ui_claim", return_value=automation.UiOutcome(automation.STATE_SUCCESS, "ok", {})) as called:
            outcome = get_adapter("workbuddy").claim(dry_run=True)
        self.assertIs(outcome.status, ClaimStatus.SUCCESS)
        self.assertTrue(called.call_args.kwargs["dry_run"])
        # 旧占位状态仍可用于外部适配器
        self.assertEqual(ClaimStatus.NOT_IMPLEMENTED.value, "not_implemented")

    def test_register_custom_adapter(self):
        class FakeAdapter(BaseAdapter):
            id = "fake-tool"
            name = "Fake Tool"
            daily_amount = 7
            claim_steps = ("do it",)

        register(FakeAdapter)
        self.addCleanup(unregister, "fake-tool")
        self.assertIn("fake-tool", adapter_ids())
        self.assertIsInstance(get_adapter("fake-tool"), FakeAdapter)
        self.assertIn("fake-tool", adapter_ids())  # 排序稳定

    def test_register_duplicate_id_raises(self):
        class Dup(BaseAdapter):
            id = "workbuddy"
            name = "Dup"
            daily_amount = 1
            claim_steps = ("x",)

        with self.assertRaises(AdapterError):
            register(Dup)
        self.assertEqual(adapter_ids(), BUILTIN_IDS)

    def test_register_replace_flag(self):
        original = get_adapter("trae-cn")

        class Replacement(BaseAdapter):
            id = "trae-cn"
            name = "Trae (custom)"
            daily_amount = 99
            claim_steps = ("x",)

        self.addCleanup(register, original, replace=True)
        register(Replacement, replace=True)
        self.assertEqual(get_adapter("trae-cn").name, "Trae (custom)")

    def test_register_invalid_definitions_raise(self):
        cases = {
            "no id": {"id": "", "name": "x", "daily_amount": 1, "claim_steps": ("x",)},
            "bad id": {"id": "Bad ID", "name": "x", "daily_amount": 1, "claim_steps": ("x",)},
            "no name": {"id": "ok-id", "name": "", "daily_amount": 1, "claim_steps": ("x",)},
            "zero amount": {"id": "ok-id", "name": "x", "daily_amount": 0, "claim_steps": ("x",)},
            "bad refresh": {"id": "ok-id", "name": "x", "daily_amount": 1, "refresh_time": "25:99", "claim_steps": ("x",)},
            "no steps": {"id": "ok-id", "name": "x", "daily_amount": 1, "claim_steps": ()},
        }
        for label, attrs in cases.items():
            with self.subTest(label):
                fake = type("Fake", (BaseAdapter,), attrs)
                with self.assertRaises(AdapterError):
                    register(fake)
        self.assertEqual(adapter_ids(), BUILTIN_IDS)

    def test_register_non_adapter_raises(self):
        with self.assertRaises(AdapterError):
            register(object())

    def test_discover_is_idempotent(self):
        discover()
        discover()
        self.assertEqual(adapter_ids(), BUILTIN_IDS)

    def test_load_extra_modules(self):
        with tempfile.TemporaryDirectory() as tmp:
            module = Path(tmp) / "aich_test_extra_adapter.py"
            module.write_text(
                "from app.adapters import BaseAdapter, register\n"
                "class Extra(BaseAdapter):\n"
                "    id = 'extra-from-module'\n    name = 'Extra'\n    daily_amount = 3\n    claim_steps = ('s',)\n"
                "register(Extra)\n",
                encoding="utf-8",
            )
            sys.path.insert(0, tmp)
            try:
                loaded = load_extra_modules(["aich_test_extra_adapter"])
                self.assertEqual(loaded, ["aich_test_extra_adapter"])
                self.assertIn("extra-from-module", adapter_ids())
            finally:
                sys.path.remove(tmp)
                sys.modules.pop("aich_test_extra_adapter", None)
                unregister("extra-from-module")
        self.assertEqual(adapter_ids(), BUILTIN_IDS)




class LaunchTests(unittest.TestCase):
    def test_not_configured_returns_hint_without_error(self):
        for adapter in all_adapters():
            outcome = adapter.launch({})
            self.assertFalse(outcome.ok)
            self.assertEqual(outcome.kind, "not_configured")
            self.assertIn("launch_command", outcome.message)
            self.assertIn(adapter.id, outcome.message)

    def test_disabled_tool(self):
        outcome = get_adapter("workbuddy").launch({"enabled": False})
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.kind, "disabled")

    def test_missing_binary(self):
        outcome = get_adapter("workbuddy").launch({"launch_command": "definitely-not-a-real-binary-xyz"})
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.kind, "launch_failed")

    def test_launch_success_runs_command_detached(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "marker.txt"
            outcome = get_adapter("workbuddy").launch(
                {"launch_command": sys.executable, "launch_args": ["-c", f"open(r'{marker}', 'w').write('ok')"]}
            )
            self.assertTrue(outcome.ok, outcome.message)
            self.assertEqual(outcome.kind, "launched")
            self.assertIsInstance(outcome.pid, int)
            for _ in range(100):
                if marker.exists():
                    break
                time.sleep(0.05)
            self.assertEqual(marker.read_text(encoding="utf-8"), "ok")

    def test_launch_failure_is_reported_not_raised(self):
        outcome = get_adapter("qoder-cn").launch({"launch_command": "/nonexistent/dir/binary"})
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.kind, "launch_failed")
        self.assertIn("启动失败", outcome.message)

    def test_launch_url_uses_webbrowser(self):
        with mock.patch.object(launcher.webbrowser, "open", return_value=True) as opened:
            outcome = get_adapter("trae-cn").launch({"launch_url": "https://example.com/rewards"})
        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.kind, "opened_url")
        opened.assert_called_once()

    def test_launch_url_without_browser_reports_failure(self):
        with mock.patch.object(launcher.webbrowser, "open", return_value=False):
            outcome = get_adapter("trae-cn").launch({"launch_url": "https://example.com/"})
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.kind, "launch_failed")

    def test_launch_url_rejects_non_http(self):
        outcome = get_adapter("trae-cn").launch({"launch_url": "file:///etc/passwd"})
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.kind, "launch_failed")


if __name__ == "__main__":
    unittest.main()
