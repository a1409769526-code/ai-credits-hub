"""自动领取能力的如实标注与第二批骨架（未注册）：只读检查，不注册、不点击、不启动 GUI。"""
from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

try:
    from .helpers import discover
except ImportError:  # pragma: no cover
    from helpers import discover

discover()

from app.adapters import ClaimStatus, all_adapters, unregistered_adapters  # noqa: E402
from app.adapters.base import CAPABILITY_LABEL, BaseAdapter, ClaimOutcome  # noqa: E402
from app.cli import main  # noqa: E402

SKELETON_IDS = ["aipy", "codearts", "minimax-code"]
VERIFIED = {"workbuddy", "qoder-cn", "trae-cn"}


class CapabilityTests(unittest.TestCase):
    def test_registered_adapters_are_labelled_truthfully(self):
        for adapter in all_adapters():
            capability = adapter.capability()
            expected = "supported" if adapter.id in VERIFIED else "unsupported"
            with self.subTest(adapter=adapter.id):
                self.assertEqual((capability["auto_claim"], capability["auto_claim_label"]), (expected, CAPABILITY_LABEL[expected]))
                self.assertTrue(capability["registered"])
                self.assertTrue(capability["auto_claim_note"])  # 每个都有可核对的验证情况说明
        # 「已验证」只出现在 README 记录了真实成功样本的三个工具上；ZCode 设计上不点击
        self.assertEqual({a.id for a in all_adapters() if a.capability()["auto_claim"] == "supported"}, VERIFIED)
        zcode = next(a for a in all_adapters() if a.id == "zcode").capability()
        self.assertEqual((zcode["auto_claim"], zcode["auto_claim_short"]), ("unsupported", "只识别不点击"))

    def test_unregistered_skeletons(self):
        skeletons = unregistered_adapters()
        self.assertEqual(sorted(a.id for a in skeletons), SKELETON_IDS)
        self.assertTrue({a.id for a in all_adapters()}.isdisjoint(SKELETON_IDS))  # 不进看板 / claim --all
        self.assertEqual(sorted(a.id for a in unregistered_adapters()), SKELETON_IDS)  # 幂等
        for adapter in skeletons:
            with self.subTest(adapter=adapter.id):
                capability = adapter.capability()
                self.assertEqual((capability["auto_claim"], capability["auto_claim_label"], capability["registered"]), ("unsupported", "不支持", False))
                self.assertIn(capability["source_level"], ("official_verified", "community_unverified"))
                self.assertIn("未注册骨架", capability["auto_claim_note"])
                with mock.patch("app.automation.run_ui_claim", side_effect=AssertionError("骨架不得进入界面领取流程")), mock.patch("subprocess.Popen", side_effect=AssertionError("骨架不得启动任何进程")):
                    outcome = adapter.claim()  # 不启动 GUI / CLI、不点击
                self.assertIn(outcome.status, (ClaimStatus.UNKNOWN, ClaimStatus.NOT_IMPLEMENTED))
                self.assertFalse(outcome.ok)

    def test_inference_rules(self):
        class Placeholder(BaseAdapter):
            id = "t-placeholder"
            name = "T"

        class Clicker(BaseAdapter):
            id = "t-clicker"
            name = "C"

            def claim(self, *, dry_run: bool = False, tool_config=None, screenshot_dir=None) -> ClaimOutcome:
                return ClaimOutcome(ClaimStatus.SUCCESS, "x")

        class Verified(Clicker):
            id = "t-verified"
            auto_claim_verified = True

        class ReadOnly(Clicker):
            id = "t-readonly"
            auto_claim_level = "unsupported"

        class Bogus(Clicker):  # 非法取值：回落到推断，不抛异常
            id = "t-bogus"
            auto_claim_level = "maybe"

        class Maybe(Clicker):  # verified 不是 True（None / False）都算未验证
            id = "t-maybe"
            auto_claim_verified = False

        levels = [cls().capability()["auto_claim"] for cls in (Placeholder, Clicker, Verified, ReadOnly, Bogus, Maybe)]
        self.assertEqual(levels, ["unsupported", "unverified", "supported", "unsupported", "unverified", "unverified"])
        self.assertEqual(Placeholder().capability()["auto_claim_short"], "")  # 为空 → 列表显示「安全占位」
        self.assertFalse(Clicker().capability()["registered"])
        self.assertEqual(sorted(a.id for a in unregistered_adapters()), SKELETON_IDS)  # 测试里的临时类不会混进骨架列表


class CapabilityCliTests(unittest.TestCase):
    def test_list_labels(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {"AICH_CONFIG": str(Path(tmp.name) / "config.json"), "AICH_DATA_FILE": str(Path(tmp.name) / "credits.json"), "AICH_LOG_FILE": str(Path(tmp.name) / "app.log")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

        def run(*args) -> str:
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(out):
                self.assertEqual(main(list(args)), 0)
            return out.getvalue()

        out = run("list")
        self.assertIn("已验证", out)
        self.assertIn("不支持（只识别不点击）", out)
        self.assertNotIn("codearts", out)  # 未注册骨架不出现在普通列表
        out = run("list", "--capabilities")
        for tool_id in ["workbuddy", "qoder-cn", "trae-cn", "zcode", *SKELETON_IDS]:
            self.assertIn(tool_id, out)
        self.assertEqual(out.count("否（不进看板 / claim --all）"), 3)
        self.assertIn("官方文档（客户端未实测）", out)
        self.assertIn("社区口径（未核实）", out)
        self.assertIn("2026-12-27 自动 +50 并验证", out)
        self.assertFalse(Path(env["AICH_DATA_FILE"]).exists())  # 只读：不落盘


if __name__ == "__main__":
    unittest.main()
