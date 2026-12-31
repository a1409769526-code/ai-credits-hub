"""命令行：各子命令的输出、退出码与数据落盘。"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

try:
    from .helpers import discover, freeze_clock
except ImportError:  # pragma: no cover
    from helpers import discover, freeze_clock

discover()

from app import __version__  # noqa: E402
from app.cli import main  # noqa: E402
from app.config import EXAMPLE_CONFIG_FILE  # noqa: E402


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config_path = self.root / "config.json"
        self.data_path = self.root / "data" / "credits.json"
        env = {"AICH_CONFIG": str(self.config_path), "AICH_DATA_FILE": str(self.data_path), "AICH_LOG_FILE": str(self.root / "app.log")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        # 绝不在测试中打开真实浏览器
        browser = mock.patch("webbrowser.open", return_value=True)
        self.browser_open = browser.start()
        self.addCleanup(browser.stop)
        # 冻结在周二 09:00：ZCode Weekend Build 不在可领取时段，结果与真实日期无关
        freeze_clock(self, "2026-12-22T09:00:00")

    def _run(self, *args) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = main(list(args))
        return code, out.getvalue()

    def _write_config(self, data) -> None:
        self.config_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    # ---- 基础 ------------------------------------------------------------
    def test_version_and_help(self):
        code, out = self._run("--version")
        self.assertEqual(code, 0)
        self.assertIn(__version__, out)
        code, out = self._run("help")
        self.assertEqual(code, 0)
        self.assertIn("schedule", out)

    def test_unknown_command_is_usage_error(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            main(["no-such-command"])
        self.assertEqual(ctx.exception.code, 2)

    def test_unknown_tool_reports_error(self):
        code, out = self._run("mark", "nope")
        self.assertEqual(code, 2)
        self.assertIn("未知工具", out)

    # ---- status ----------------------------------------------------------
    def test_status_json(self):
        code, out = self._run("status", "--json")
        self.assertEqual(code, 0)
        snapshot = json.loads(out)
        self.assertEqual([t["id"] for t in snapshot["tools"]], ["workbuddy", "qoder-cn", "trae-cn", "zcode"])
        self.assertTrue(snapshot["config_missing"])  # 未提供 config.json 时照常运行

    def test_status_table(self):
        code, out = self._run("status")
        self.assertEqual(code, 0)
        self.assertIn("本轮已领 0/4", out)
        for needle in ("workbuddy", "WorkBuddy", "Qoder 国内版", "Trae 国内版", "可领", "00:00*", "下次提醒", "zcode", "ZCode", "未开放"):
            self.assertIn(needle, out)

    def test_status_single_tool(self):
        code, out = self._run("status", "qoder-cn")
        self.assertEqual(code, 0)
        self.assertIn("qoder-cn", out)
        self.assertNotIn("workbuddy", out)
        code, out = self._run("status", "nope")
        self.assertEqual(code, 2)

    # ---- mark / balance --------------------------------------------------
    def test_mark_and_undo(self):
        code, out = self._run("mark", "workbuddy")
        self.assertEqual(code, 0)
        self.assertIn("WorkBuddy：已标记领取 +100", out)
        code, out = self._run("status")
        self.assertIn("本轮已领 1/4", out)
        self.assertIn("已领", out)
        code, out = self._run("mark", "workbuddy")
        self.assertIn("本轮已标记过", out)
        code, out = self._run("mark", "--undo", "workbuddy")
        self.assertIn("已撤销本轮标记（移除 1 条记录）", out)
        code, out = self._run("mark", "--undo", "workbuddy")
        self.assertIn("没有可撤销的记录", out)
        self.assertEqual(json.loads(self.data_path.read_text(encoding="utf-8"))["tools"]["workbuddy"]["claims"], [])

    def test_mark_requires_tool_or_all(self):
        code, out = self._run("mark")
        self.assertEqual(code, 2)
        code, out = self._run("mark", "--all")
        self.assertEqual(code, 0)
        self.assertIn("本轮已领 4/4", self._run("status")[1])

    def test_balance(self):
        code, out = self._run("balance", "qoder-cn", "350")
        self.assertEqual(code, 0)
        self.assertIn("余额已记录为 350 积分（手动录入，工具未核验", out)
        code, out = self._run("balance", "zcode", "1000", "--unit", "tokens")
        self.assertEqual(code, 0)
        self.assertIn("余额已记录为 1000 tokens", out)
        code, out = self._run("balance", "qoder-cn", "abc")
        self.assertEqual(code, 2)
        self.assertIn("余额必须是数字", out)
        status = json.loads(self._run("status", "--json")[1])
        qoder = next(t for t in status["tools"] if t["id"] == "qoder-cn")
        self.assertEqual(qoder["balance"], 350)

    # ---- open / claim ----------------------------------------------------
    def test_open_without_config_hints_and_exits_nonzero(self):
        code, out = self._run("open", "workbuddy")
        self.assertEqual(code, 1)
        self.assertIn("launch_command", out)
        self.assertIn("尚未配置", out)

    def test_open_with_config(self):
        self._write_config({"tools": {"trae-cn": {"launch_command": sys.executable, "launch_args": ["-c", "pass"]}}})
        code, out = self._run("open", "trae-cn")
        self.assertEqual(code, 0)
        self.assertIn("已启动 Trae 国内版", out)

    def test_open_missing_binary(self):
        self._write_config({"tools": {"trae-cn": {"launch_command": "definitely-not-a-real-binary-xyz"}}})
        code, out = self._run("open", "trae-cn")
        self.assertEqual(code, 1)
        self.assertIn("找不到可执行命令", out)

    def test_claim_needs_login_exits_nonzero(self):
        from app import automation

        with mock.patch(
            "app.adapters._ui.run_ui_claim",
            return_value=automation.UiOutcome(automation.STATE_NEED_LOGIN, "登录已失效，已停止", {"screenshots": ["data/screenshots/qoder-cn-x-pre.png"]}),
        ):
            code, out = self._run("claim", "qoder-cn")
        self.assertEqual(code, 1)
        self.assertIn("[need_login]", out)
        self.assertIn("登录已失效", out)
        self.assertIn("截图证据", out)

    def test_claim_dry_run_claimed_exits_zero_and_passes_flag(self):
        from app import automation

        outcome = automation.UiOutcome(automation.STATE_CLAIMED, "识别为今日已领取，未点击", {"screenshots": []})
        with mock.patch("app.adapters._ui.run_ui_claim", return_value=outcome) as called:
            code, out = self._run("claim", "workbuddy", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("[already_claimed]", out)
        self.assertTrue(called.call_args.kwargs["dry_run"])
        self.assertEqual(called.call_args.kwargs["adapter_id"], "workbuddy")

    def test_claim_without_tool_or_all_is_usage_error(self):
        code, out = self._run("claim")
        self.assertEqual(code, 2)
        self.assertIn("--all", out)
        code, out = self._run("claim", "workbuddy", "--all")
        self.assertEqual(code, 2)
        code, out = self._run("claim", "nope")
        self.assertEqual(code, 2)
        self.assertIn("未知工具", out)

    def test_claim_all_json_and_records_claimed(self):
        from app import automation

        def fake_run(profile, **kwargs):
            if kwargs["adapter_id"] == "qoder-cn":
                return automation.UiOutcome(automation.STATE_NEED_LOGIN, "需要登录", {})
            if kwargs["adapter_id"] == "trae-cn":
                return automation.UiOutcome(automation.STATE_UNKNOWN, "状态未知", {})
            return automation.UiOutcome(automation.STATE_CLAIMED, "今日已领", {})

        with mock.patch("app.adapters._ui.run_ui_claim", side_effect=fake_run):
            code, out = self._run("claim", "--all", "--dry-run", "--json")
        self.assertEqual(code, 1)  # 有一个 need_login / unknown
        payload = json.loads(out)
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["exit_code"], 1)
        self.assertEqual([r["tool_id"] for r in payload["results"]], ["workbuddy", "qoder-cn", "trae-cn", "zcode"])
        statuses = {r["tool_id"]: r["status"] for r in payload["results"]}
        # zcode：周二不在 Weekend Build 时段 → not_open（不启动 GUI、不算错误）
        self.assertEqual(statuses, {"workbuddy": "already_claimed", "qoder-cn": "need_login", "trae-cn": "unknown", "zcode": "not_open"})
        # dry-run 不写 store
        self.assertFalse(self.data_path.exists())

    def test_claim_records_auto_when_ui_confirms_claimed(self):
        from app import automation

        outcome = automation.UiOutcome(automation.STATE_CLAIMED, "识别为今日已领取", {})
        with mock.patch("app.adapters._ui.run_ui_claim", return_value=outcome):
            code, out = self._run("claim", "workbuddy")
        self.assertEqual(code, 0)
        self.assertIn("[already_claimed]", out)
        snapshot = json.loads(self._run("status", "--json")[1])
        workbuddy = next(t for t in snapshot["tools"] if t["id"] == "workbuddy")
        self.assertTrue(workbuddy["claimed"])
        self.assertEqual(workbuddy["claimed_source"], "auto")
        # 再次 claim 直接短路，不再触发 UI（mock 已退出也会返回 already_claimed）
        code, out = self._run("claim", "workbuddy")
        self.assertEqual(code, 0)
        self.assertIn("本轮已领取", out)

    # ---- schedule / steps / list ----------------------------------------
    def test_schedule_show(self):
        code, out = self._run("schedule")
        self.assertEqual(code, 0)
        self.assertIn("调度：已启用", out)
        self.assertIn("10:05", out)
        self.assertIn("不会自动登录", out)
        self.assertIn("cron", out)

    def test_schedule_json_and_run(self):
        code, out = self._run("schedule", "--json")
        self.assertEqual(code, 0)
        info = json.loads(out)
        self.assertTrue(info["enabled"])
        self.assertEqual(len(info["items"]), 4)
        self.assertEqual(info["items"][-1]["remind_at"], "批次开始")  # zcode：每批次开始时提醒
        code, out = self._run("schedule", "--run")
        self.assertEqual(code, 0)
        events = json.loads(self.data_path.read_text(encoding="utf-8"))["events"]
        reminders = [e for e in events if e["code"] == "reminder_claim"]
        # 冻结在周二 09:00：只有 qoder-cn 上一轮（10:00 刷新）的 10:05 提醒已错过 → catch_up 立即补发；
        # workbuddy / trae-cn 今天 10:05 的提醒还没到；zcode 不在 Weekend Build 时段 → 不提醒
        self.assertEqual([e["tool"] for e in reminders], ["qoder-cn"])
        self.assertEqual(self.browser_open.call_args_list, [mock.call("http://127.0.0.1:8765/")])  # 同一批提醒只打开一次看板

    def test_steps_and_list(self):
        code, out = self._run("steps", "qoder-cn")
        self.assertEqual(code, 0)
        self.assertIn("Rewards center", out)
        code, out = self._run("list")
        self.assertEqual(code, 0)
        self.assertIn("安全占位", out)
        self.assertIn("trae-cn", out)

    # ---- init / 配置 -----------------------------------------------------
    def test_init_creates_config_from_example(self):
        code, out = self._run("init")
        self.assertEqual(code, 0)
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), EXAMPLE_CONFIG_FILE.read_text(encoding="utf-8"))
        code, out = self._run("init")
        self.assertEqual(code, 0)
        self.assertIn("已存在", out)
        self.config_path.write_text("{}", encoding="utf-8")
        code, out = self._run("init", "--force")
        self.assertEqual(code, 0)
        self.assertIn("launch_command", self.config_path.read_text(encoding="utf-8"))

    def test_config_file_is_used(self):
        self._write_config({"tools": {"trae-cn": {"enabled": False}}})
        snapshot = json.loads(self._run("status", "--json")[1])
        self.assertEqual([t["id"] for t in snapshot["tools"]], ["workbuddy", "qoder-cn", "zcode"])
        self.assertFalse(snapshot["config_missing"])

    def test_invalid_config_reports_config_error(self):
        self.config_path.write_text('{"server": {"port": "abc"}}', encoding="utf-8")
        code, out = self._run("status")
        self.assertEqual(code, 2)
        self.assertIn("配置错误", out)

    def test_data_flag_overrides_env(self):
        other = self.root / "other.json"
        code, _ = self._run("--data", str(other), "mark", "workbuddy")
        self.assertEqual(code, 0)
        self.assertTrue(other.exists())
        self.assertFalse(self.data_path.exists())


if __name__ == "__main__":
    unittest.main()
