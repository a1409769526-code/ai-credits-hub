"""第二批平台骨架离线测试：华为云码道 CodeArts / MiniMax Code / AiPy Pro 爱派 Trustoken。

全部离线：不启动 GUI/CLI、不打开网页、不联网、不读取任何客户端本地数据。验证：
- 三个骨架不进注册表（等价 enabled=false 守卫）：config 中即使写 enabled=true 也被忽略，CLI 视为未知工具；
- claim() 在 dry-run / 真实调用、任何 tool_config 下恒返回 unknown 且零副作用（不启动、不打开网页、不点击、不重试）；
- plan 状态机：仅当识别为可领且所有守卫（已登录、已校准、活动/版本/时段/平台）全部确认时才可能单次点击；
- 各平台纯函数：CodeArts 限时活动时间窗（UTC+8）与套餐积分、MiniMax 连签周期、AiPy 签到时段与灵石换算。
"""
from __future__ import annotations

import inspect
import io
import itertools
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

try:
    from .helpers import discover, freeze_clock
except ImportError:  # pragma: no cover
    from helpers import discover, freeze_clock

discover()

from app import adapters as registry  # noqa: E402
from app import automation, launcher  # noqa: E402
from app.adapters import ClaimStatus, adapter_ids, all_adapters, get_adapter  # noqa: E402
from app.adapters import aipy, codearts, minimax_code  # noqa: E402
from app.cli import main  # noqa: E402
from app.config import load_config  # noqa: E402
from app.hub import Hub  # noqa: E402

SUPPORTED_IDS = ["workbuddy", "qoder-cn", "trae-cn"]
# zcode（Weekend Build）已校准并默认启用：进入看板与 claim --all，但界面巡检绝不点击
ENABLED_IDS = SUPPORTED_IDS + ["zcode"]
BUILTIN_IDS = SUPPORTED_IDS + ["zcode"]
SKELETON_MODULES = {"codearts": codearts, "minimax-code": minimax_code, "aipy": aipy}
INSTANCES = {
    "codearts": codearts.CodeartsAdapter(),
    "minimax-code": minimax_code.MiniMaxCodeAdapter(),
    "aipy": aipy.AipyAdapter(),
}
STATES = ("unknown", "claimable", "claimed", "need_login", "need_captcha", "success", "", None)


class SkeletonTestCase(unittest.TestCase):
    """骨架公共断言（基类不含 test_ 方法）。"""

    def assert_claim_is_inert(self, adapter, expected_action: str, check_detail=None) -> None:
        """dry-run 与真实调用、任何 tool_config（含强行 enabled/calibrated 覆盖）下都恒 unknown 且零副作用。"""
        configs = (None, {}, {"enabled": True}, {"enabled": True, "calibrated": True, "ui_profile": {"calibrated": True}})
        with tempfile.TemporaryDirectory() as tmp:
            screenshot_dir = Path(tmp) / "screenshots"
            for dry_run in (True, False):
                for tool_config in configs:
                    with self.subTest(dry_run=dry_run, tool_config=tool_config), mock.patch(
                        "app.launcher.launch_tool", side_effect=AssertionError("骨架不得启动任何 GUI/CLI")
                    ), mock.patch(
                        "app.adapters._ui.run_ui_claim", side_effect=AssertionError("骨架不得调用 GUI 自动化")
                    ), mock.patch.object(
                        launcher.webbrowser, "open", side_effect=AssertionError("骨架不得打开网页")
                    ), mock.patch(
                        "subprocess.Popen", side_effect=AssertionError("骨架不得启动任何子进程")
                    ):
                        outcome = adapter.claim(dry_run=dry_run, tool_config=tool_config, screenshot_dir=screenshot_dir)
                    self.assertIs(outcome.status, ClaimStatus.UNKNOWN)
                    self.assertFalse(outcome.ok)
                    detail = outcome.detail
                    self.assertFalse(detail["clicked"])
                    self.assertEqual(detail["recognized"], "unknown")
                    self.assertEqual(detail["attempts"], 1)
                    self.assertEqual(detail["actions"], [])
                    self.assertEqual(detail["screenshots"], [])
                    self.assertEqual(detail["method"], "skeleton")
                    self.assertEqual(detail["planned_action"], expected_action)
                    self.assertTrue(detail["pending_login"])
                    self.assertTrue(detail["pending_calibration"])
                    self.assertTrue(detail["entry_untested"])
                    self.assertFalse(detail["registered"])
                    if check_detail is not None:
                        check_detail(detail)
            self.assertFalse(screenshot_dir.exists())  # 未截图、未创建证据目录
            self.assertEqual(os.listdir(tmp), [])


class Batch2RegistryTests(unittest.TestCase):
    def test_batch2_skeletons_stay_out_of_registry(self):
        # 不进每日自动领取注册表（等价 enabled=false 守卫）：现有已支持平台与 zcode 的注册实例不受影响
        self.assertEqual(adapter_ids(), BUILTIN_IDS)
        self.assertEqual([a.id for a in all_adapters()], BUILTIN_IDS)
        for tool_id in SKELETON_MODULES:
            with self.subTest(tool_id=tool_id):
                self.assertIsNone(get_adapter(tool_id))
                self.assertNotIn(tool_id, adapter_ids())
        self.assertEqual(get_adapter("trae-cn").daily_amount, 50)
        self.assertEqual(get_adapter("zcode").daily_amount, 100_000_000)

    def test_discover_imports_skeleton_modules_without_registering(self):
        with self.assertNoLogs("aich", level="ERROR"):
            loaded = registry.discover()
        for name in ("codearts", "minimax_code", "aipy"):
            self.assertIn(name, loaded)
        self.assertEqual(adapter_ids(), BUILTIN_IDS)

    def test_skeleton_definitions_would_be_valid_if_registered(self):
        # 定义本身合法（id/名称/每日数值/刷新时刻/入口步骤），将来校准后可直接 register 而无需改名
        for tool_id, adapter in INSTANCES.items():
            with self.subTest(tool_id=tool_id):
                registry._validate(adapter)
                self.assertRegex(adapter.id, registry._ID_RE)
                self.assertNotIn(adapter.id, BUILTIN_IDS)
                self.assertEqual(adapter.describe()["id"], tool_id)
                self.assertEqual(set(adapter.launch_hints), {"darwin", "win32", "linux"})
                self.assertIn("未注册", adapter.notes)

    def test_config_enabled_true_cannot_add_skeletons(self):
        tools = {tool_id: {"enabled": True} for tool_id in SKELETON_MODULES}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                json.dumps({"tools": tools, "data_file": str(Path(tmp) / "credits.json"), "log_file": ""}), encoding="utf-8"
            )
            config = load_config(path)
            for tool_id in SKELETON_MODULES:
                self.assertTrue(any(tool_id in w for w in config.warnings), tool_id)  # “没有对应的适配器，已被忽略”
            hub = Hub(config, browser=lambda url: False, clock=lambda: datetime(2026, 12, 22, 9, 0, 0))
            self.assertEqual([a.id for a in hub.adapters()], ENABLED_IDS)
            snapshot = hub.snapshot()
            self.assertEqual([t["id"] for t in snapshot["tools"]], ENABLED_IDS)
            for tool_id in SKELETON_MODULES:
                with self.subTest(tool_id=tool_id), self.assertRaises(KeyError):
                    hub.claim(tool_id, dry_run=True)

    def test_cli_claim_rejects_skeleton_ids_and_all_skips_them(self):
        def run(*args):
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(out):
                return main(list(args)), out.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            env = {name: str(Path(tmp) / filename) for name, filename in (("AICH_CONFIG", "config.json"), ("AICH_DATA_FILE", "credits.json"), ("AICH_LOG_FILE", "app.log"))}
            freeze_clock(self, "2026-12-22T09:00:00")  # 周二：zcode 不在 Weekend Build 时段 → not_open
            with mock.patch.dict(os.environ, env), mock.patch("webbrowser.open", return_value=True):
                for tool_id in SKELETON_MODULES:
                    with self.subTest(tool_id=tool_id), mock.patch(
                        "app.adapters._ui.run_ui_claim", side_effect=AssertionError("不得触发 UI 自动化")
                    ):
                        code, out = run("claim", tool_id, "--dry-run", "--json")
                    self.assertEqual(code, 2)
                    self.assertIn("未知工具", out)
                # --all 只处理已启用且已注册的工具：三个骨架不在结果里，也不会触发它们的任何界面
                outcomes = [
                    automation.UiOutcome(automation.STATE_CLAIMED, "识别为今日已领取，未点击", {"clicked": False}),
                    automation.UiOutcome(automation.STATE_UNKNOWN, "unknown，未点击", {"clicked": False}),
                    automation.UiOutcome(automation.STATE_WOULD_CLAIM, "可领取（dry-run 未点击）", {"clicked": False}),
                ]
                with mock.patch("app.adapters._ui.run_ui_claim", side_effect=outcomes) as called:
                    code, out = run("claim", "--all", "--dry-run", "--json")
                self.assertEqual(code, 1)  # 含一个 unknown
                payload = json.loads(out)
                self.assertEqual([r["tool_id"] for r in payload["results"]], ENABLED_IDS)
                # zcode 时段未开放：不触发 UI 自动化（三端仍走 run_ui_claim）
                self.assertEqual([c.kwargs["adapter_id"] for c in called.call_args_list], SUPPORTED_IDS)
                statuses = {r["tool_id"]: r["status"] for r in payload["results"]}
                self.assertEqual(statuses["zcode"], "not_open")
                self.assertTrue(all(r["detail"]["clicked"] is False for r in payload["results"]))
                self.assertFalse((Path(tmp) / "credits.json").exists())  # dry-run 不写 store

    def test_skeleton_sources_do_not_touch_local_credentials(self):
        # 明确禁止离线读客户端 SQLite 等本地数据提取 token/cookie：骨架源码不得出现相关访问
        forbidden = ("sqlite3", "keyring", "browser_cookie3", "BrowserCookie", "pycookiecheat", "Login Data", "Cookies")
        for tool_id, module in SKELETON_MODULES.items():
            source = Path(module.__file__).read_text(encoding="utf-8")
            with self.subTest(tool_id=tool_id):
                for needle in forbidden:
                    self.assertNotIn(needle, source)
                self.assertNotIn("subprocess", source)
        self.assertTrue(aipy.TOKEN_EXTRACTION_PROHIBITED)


class PlanActionExhaustiveTests(unittest.TestCase):
    def test_plan_never_allows_click_unless_claimable_and_every_gate_confirmed(self):
        """穷举 state × dry_run × 全部守卫布尔组合：只有「可领 + 全部守卫为真」才返回 would_claim/click_once。"""
        click_actions = (codearts.ACTION_CLICK_ONCE, codearts.ACTION_WOULD_CLAIM)
        for tool_id, module in SKELETON_MODULES.items():
            plan = module.plan_action
            gates = [
                name
                for name, param in inspect.signature(plan).parameters.items()
                if param.kind is inspect.Parameter.KEYWORD_ONLY and name not in ("dry_run", "already_clicked")
            ]
            with self.subTest(tool_id=tool_id, gates=gates):
                for values in itertools.product((True, False), repeat=len(gates)):
                    kwargs = dict(zip(gates, values))
                    # pending_login=True 表示“待登录”（拦截），与其余守卫方向相反
                    confirmed = kwargs["pending_login"] is False and all(v for k, v in kwargs.items() if k != "pending_login")
                    for state in STATES:
                        for dry_run in (True, False):
                            action = plan(state, dry_run=dry_run, **kwargs)
                            self.assertIsInstance(action, str)
                            if state == "claimable" and confirmed:
                                self.assertEqual(action, module.ACTION_WOULD_CLAIM if dry_run else module.ACTION_CLICK_ONCE)
                            else:
                                self.assertNotIn(action, click_actions)
                # 已点击过：任何状态、任何守卫组合都绝不重试
                for state in STATES:
                    for values in itertools.product((True, False), repeat=len(gates)):
                        self.assertEqual(plan(state, already_clicked=True, **dict(zip(gates, values))), module.ACTION_STOP_NO_RETRY)
                # 默认参数即安全：pending login 默认停下
                for state in STATES:
                    self.assertEqual(plan(state), module.ACTION_STOP_NEED_LOGIN if state != "need_captcha" else module.ACTION_STOP_NEED_CAPTCHA)


class CodeartsSkeletonTests(SkeletonTestCase):
    def setUp(self):
        self.adapter = INSTANCES["codearts"]

    def test_facts_official_source_and_plan_rewards(self):
        self.assertEqual(codearts.SOURCE_LEVEL, "official_verified")
        self.assertEqual(codearts.SOURCE_URL, "https://support.huaweicloud.com/offers-codeartsagent/codeartsagent_offers_0004.html")
        self.assertEqual(codearts.SOURCE_UPDATED, "2026-11-27")
        self.assertEqual(codearts.PLAN_REWARDS, {"个人体验版": 50, "轻享版": 50, "畅享版": 100, "优享版": 100, "尊享版": 150})
        for plan, reward in codearts.PLAN_REWARDS.items():
            with self.subTest(plan=plan):
                self.assertEqual(codearts.reward_for_plan(plan), reward)
        self.assertEqual(codearts.reward_for_plan(" 尊享版 "), 150)
        for unknown in (None, "", "企业版", "unknown", 123):
            self.assertIsNone(codearts.reward_for_plan(unknown))  # 套餐未知不猜测
        self.assertEqual((codearts.ACTIVITY_START, codearts.ACTIVITY_END), ("2026-10-27 20:00:00", "2026-12-31 23:59:59"))
        self.assertEqual(codearts.ACTIVITY_TYPE, "limited_time")
        self.assertEqual(codearts.VALIDITY, "当日领取当日有效")
        self.assertIn("限时福利", codearts.ENTRY_IDE)
        self.assertIn("每日领取", codearts.ENTRY_IDE)
        self.assertIn("活动福利", codearts.ENTRY_CONSOLE)
        self.assertIn("每日领取", codearts.ENTRY_CONSOLE)
        self.assertFalse(codearts.LOCAL_CLIENT_FOUND)
        self.assertFalse(codearts.AUTO_CLAIM_REGISTERED)
        self.assertEqual(self.adapter.daily_amount, 50)  # 最低档仅作元数据展示，未注册不进入看板汇总
        self.assertIsNone(self.adapter.refresh_time)
        self.assertEqual(self.adapter.expiry_days, 1)
        self.assertEqual(self.adapter.website, codearts.SOURCE_URL)
        steps = " ".join(self.adapter.claim_steps)
        for needle in ("限时福利", "活动福利", "每日领取", "积分计费", "当日领取当日有效", "2026-12-31", "待校准", "pending login"):
            self.assertIn(needle, steps)
        self.assertIn("官方已核实", self.adapter.notes)
        self.assertIn("pending login", self.adapter.notes)

    def test_activity_window_utc8_boundaries(self):
        status = codearts.activity_status
        self.assertEqual(status(datetime(2026, 10, 27, 19, 59, 59))["status"], codearts.ACTIVITY_UPCOMING)
        self.assertEqual(status(datetime(2026, 10, 27, 19, 59, 59))["active"], False)
        self.assertEqual(status(datetime(2026, 10, 27, 20, 0, 0))["status"], codearts.ACTIVITY_ACTIVE)
        self.assertEqual(status(datetime(2026, 12, 26, 14, 0, 0))["status"], codearts.ACTIVITY_ACTIVE)
        self.assertEqual(status(datetime(2026, 12, 31, 23, 59, 59))["status"], codearts.ACTIVITY_ACTIVE)  # 含结束秒
        self.assertEqual(status(datetime(2027, 1, 1, 0, 0, 0))["status"], codearts.ACTIVITY_ENDED)
        self.assertEqual(status(datetime(2027, 1, 1, 0, 0, 0))["active"], False)
        # 带时区输入按 UTC+8 换算：2026-12-31T16:00Z 即 2027-01-01 00:00（UTC+8）→ 已结束
        self.assertEqual(status(datetime(2026, 12, 31, 16, 0, 0, tzinfo=timezone.utc))["status"], codearts.ACTIVITY_ENDED)
        self.assertEqual(status(datetime(2026, 10, 27, 12, 0, 0, tzinfo=timezone.utc))["status"], codearts.ACTIVITY_ACTIVE)
        active = status(datetime(2026, 12, 26, 14, 0, 0))
        self.assertTrue(active["active"])
        self.assertEqual(active["activity_type"], "limited_time")
        self.assertEqual(active["start"], "2026-10-27T20:00:00+08:00")
        self.assertEqual(active["end"], "2026-12-31T23:59:59+08:00")
        self.assertEqual(active["seconds_until_end"], 5 * 86400 + 36000)

    def test_claim_valid_until_end_of_claim_day(self):
        end = datetime(2026, 12, 26, 23, 59, 59, tzinfo=codearts.ACTIVITY_TZ)
        self.assertEqual(codearts.claim_valid_until(datetime(2026, 12, 26, 10, 17, 45)), end)
        # 带时区输入先换算到 UTC+8 再取当日：2026-12-26 17:00Z = 2026-12-27 01:00（UTC+8）
        self.assertEqual(
            codearts.claim_valid_until(datetime(2026, 12, 26, 17, 0, tzinfo=timezone.utc)),
            datetime(2026, 12, 27, 23, 59, 59, tzinfo=codearts.ACTIVITY_TZ),
        )

    def test_guard_stops_when_activity_closed_or_plan_ineligible(self):
        plan = codearts.plan_action
        self.assertEqual(plan("need_captcha"), codearts.ACTION_STOP_NEED_CAPTCHA)
        ok = dict(pending_login=False, calibrated=True, activity_active=True, plan_eligible=True)
        self.assertEqual(plan("claimable", dry_run=True, **ok), codearts.ACTION_WOULD_CLAIM)
        self.assertEqual(plan("claimable", dry_run=False, **ok), codearts.ACTION_CLICK_ONCE)
        for dry_run in (True, False):
            # 限时活动未开始/已结束：即使识别为可领且已校准也不点击
            self.assertEqual(
                plan("claimable", dry_run=dry_run, pending_login=False, calibrated=True, activity_active=False, plan_eligible=True),
                codearts.ACTION_STOP_ACTIVITY_CLOSED,
            )
            # 未升级积分计费模式个人版套餐 / 套餐未知：不点击
            self.assertEqual(
                plan("claimable", dry_run=dry_run, pending_login=False, calibrated=True, activity_active=True, plan_eligible=False),
                codearts.ACTION_STOP_PLAN_INELIGIBLE,
            )
        self.assertEqual(plan("claimed", pending_login=False, activity_active=False, plan_eligible=True), codearts.ACTION_STOP_ACTIVITY_CLOSED)
        self.assertEqual(plan("claimable", pending_login=False, calibrated=True), codearts.ACTION_STOP_ACTIVITY_CLOSED)  # 默认即安全
        self.assertEqual(plan("claimable", pending_login=False, plan_eligible=True, activity_active=True), codearts.ACTION_STOP_UNKNOWN)
        self.assertEqual(plan("unknown", **ok), codearts.ACTION_STOP_UNKNOWN)
        self.assertEqual(plan("claimed", **ok), codearts.ACTION_STOP_ALREADY_CLAIMED)
        self.assertEqual(plan("claimable", already_clicked=True, **ok), codearts.ACTION_STOP_NO_RETRY)

    def test_claim_always_unknown_without_gui(self):
        def check(detail):
            self.assertEqual(detail["source_level"], "official_verified")
            self.assertEqual(detail["source_url"], codearts.SOURCE_URL)
            self.assertEqual(detail["unit"], "积分")
            self.assertIsNone(detail["plan"])
            self.assertFalse(detail["plan_eligible"])
            self.assertEqual(detail["plan_rewards"], codearts.PLAN_REWARDS)
            self.assertEqual(detail["validity"], "当日领取当日有效")
            self.assertEqual(detail["activity_type"], "limited_time")
            self.assertEqual(detail["activity_window"]["status"], window["status"])

        # 活动进行中 / 已结束 / 未开始：pending login 下结果不变（不依赖运行当日日期）
        for window in ({"active": True, "status": "active"}, {"active": False, "status": "ended"}, {"active": False, "status": "upcoming"}):
            with self.subTest(window=window), mock.patch.object(codearts, "activity_status", return_value=window):
                self.assert_claim_is_inert(self.adapter, codearts.ACTION_STOP_NEED_LOGIN, check)


class MinimaxCodeSkeletonTests(SkeletonTestCase):
    def setUp(self):
        self.adapter = INSTANCES["minimax-code"]

    def test_facts_community_source_marked_unverified(self):
        self.assertEqual(minimax_code.SOURCE_LEVEL, "community_unverified")
        self.assertFalse(minimax_code.OFFICIAL_VERIFIED)
        self.assertEqual(
            (
                minimax_code.BASE_DAILY_REWARD,
                minimax_code.CYCLE_DAYS,
                minimax_code.STREAK_REWARD_DAYS,
                minimax_code.STREAK_DAY_REWARD,
                minimax_code.CYCLE_TOTAL_REWARD,
                minimax_code.EXPIRY_DAYS,
            ),
            (400, 7, (4, 7), 1000, 4000, 30),
        )
        self.assertEqual(minimax_code.SCOPE, "仅限 MiniMax Code")
        self.assertIn("/checkin", minimax_code.ENTRY_CLI)
        self.assertIn("未独立核实", minimax_code.ENTRY_CLI)
        self.assertIn("未核实", minimax_code.ENTRY_CLIENT)
        self.assertEqual(minimax_code.CLI_CHANGELOG_VERSIONS_RELAYED, ("v3.0.58", "v3.0.20"))
        self.assertFalse(minimax_code.EDITION_DIFF_VERIFIED)
        self.assertFalse(minimax_code.LOCAL_CLI_FOUND)
        self.assertFalse(minimax_code.AUTO_CLAIM_REGISTERED)
        self.assertEqual(self.adapter.daily_amount, 400)
        self.assertEqual(self.adapter.expiry_days, 30)
        self.assertIsNone(self.adapter.refresh_time)
        self.assertEqual(self.adapter.website, "")  # 官方地址未核实：不编造
        steps = " ".join(self.adapter.claim_steps)
        for needle in ("每日签到", "/checkin", "未核实", "30 天有效", "4000", "仅限 MiniMax Code", "待校准", "pending login"):
            self.assertIn(needle, steps)
        self.assertIn("官方未直接核实", self.adapter.notes)
        self.assertIn("pending login", self.adapter.notes)

    def test_streak_rewards_match_weekly_total(self):
        self.assertEqual(
            [minimax_code.reward_for_streak_day(day) for day in range(1, 8)],
            [400, 400, 400, 1000, 400, 400, 1000],
        )
        self.assertEqual(minimax_code.cycle_rewards(), (400, 400, 400, 1000, 400, 400, 1000))
        self.assertEqual(sum(minimax_code.cycle_rewards()), minimax_code.CYCLE_TOTAL_REWARD)
        for invalid in (0, 8, -1, None, "4", 4.0, True):
            with self.subTest(day=invalid):
                self.assertIsNone(minimax_code.reward_for_streak_day(invalid))
        # 来源口径歧义（见模块说明）：若第 4/7 天的 1000 是额外加赠，周累计应为 4800，与来源给出的 4000 不一致
        self.assertEqual(
            minimax_code.BASE_DAILY_REWARD * minimax_code.CYCLE_DAYS
            + len(minimax_code.STREAK_REWARD_DAYS) * minimax_code.STREAK_DAY_REWARD,
            4800,
        )

    def test_claim_valid_until_adds_30_days(self):
        self.assertEqual(minimax_code.claim_valid_until(datetime(2026, 12, 26, 10, 17)), datetime(2027, 1, 25, 10, 17))

    def test_guard_needs_login_calibration_and_edition_confirmation(self):
        plan = minimax_code.plan_action
        self.assertEqual(plan("need_captcha"), minimax_code.ACTION_STOP_NEED_CAPTCHA)
        ok = dict(pending_login=False, calibrated=True, edition_confirmed=True)
        self.assertEqual(plan("claimable", dry_run=True, **ok), minimax_code.ACTION_WOULD_CLAIM)
        self.assertEqual(plan("claimable", dry_run=False, **ok), minimax_code.ACTION_CLICK_ONCE)
        for dry_run in (True, False):
            # 国内/国际版差异未核实：已校准但未确认版本 → 不点击
            self.assertEqual(
                plan("claimable", dry_run=dry_run, pending_login=False, calibrated=True),
                minimax_code.ACTION_STOP_EDITION_UNCONFIRMED,
            )
        self.assertEqual(plan("claimable", pending_login=False, edition_confirmed=True), minimax_code.ACTION_STOP_UNKNOWN)
        self.assertEqual(plan("unknown", **ok), minimax_code.ACTION_STOP_UNKNOWN)
        self.assertEqual(plan("claimed", **ok), minimax_code.ACTION_STOP_ALREADY_CLAIMED)
        self.assertEqual(plan("claimable", already_clicked=True, **ok), minimax_code.ACTION_STOP_NO_RETRY)

    def test_claim_always_unknown_without_cli_or_gui(self):
        def check(detail):
            self.assertEqual(detail["source_level"], "community_unverified")
            self.assertFalse(detail["source_verified"])
            self.assertFalse(detail["cli_installed_locally"])
            self.assertTrue(detail["pending_install"])
            self.assertEqual(detail["expiry_days"], 30)
            self.assertEqual(detail["cycle_total_reward"], 4000)
            self.assertFalse(detail["edition_diff_verified"])
            self.assertEqual(detail["entry_cli"], minimax_code.ENTRY_CLI)

        self.assert_claim_is_inert(self.adapter, minimax_code.ACTION_STOP_NEED_LOGIN, check)


class AipySkeletonTests(SkeletonTestCase):
    def setUp(self):
        self.adapter = INSTANCES["aipy"]

    def test_facts_community_source_and_token_extraction_prohibited(self):
        self.assertEqual(aipy.SOURCE_LEVEL, "community_unverified")
        self.assertFalse(aipy.OFFICIAL_VERIFIED)
        self.assertTrue(aipy.TOKEN_EXTRACTION_PROHIBITED)
        self.assertEqual(
            (aipy.REWARD_UNIT, aipy.FREE_DAILY_LINGSHI, aipy.QUOTA_PER_LINGSHI, aipy.FREE_DAILY_QUOTA),
            ("灵石", 100, 5000, 500_000),
        )
        self.assertEqual((aipy.CHECKIN_WINDOW_START, aipy.CHECKIN_WINDOW_END), ("08:00", "22:00"))
        self.assertIn("我的", aipy.ENTRY)
        self.assertEqual(aipy.PLATFORMS_REPORTED, ("Windows", "macOS", "信创"))
        self.assertFalse(aipy.LINUX_GENERIC_CONFIRMED)
        self.assertFalse(aipy.LOCAL_CLIENT_FOUND)
        self.assertFalse(aipy.AUTO_CLAIM_REGISTERED)
        self.assertEqual(self.adapter.daily_amount, 100)  # 单位灵石；未注册不进入看板汇总
        self.assertIsNone(self.adapter.refresh_time)
        self.assertIsNone(self.adapter.expiry_days)  # 来源未给出有效期 → 未知
        self.assertEqual(self.adapter.website, "")  # 官方地址未核到：不编造
        steps = " ".join(self.adapter.claim_steps)
        for needle in ("我的", "8:00-22:00", "灵石", "SQLite", "token", "Linux 通用版未确认", "待校准", "pending login"):
            self.assertIn(needle, steps)
        self.assertIn("只走界面识别", self.adapter.notes)
        self.assertIn("官方未核到", self.adapter.notes)
        self.assertIn("pending login", self.adapter.notes)

    def test_quota_to_lingstones(self):
        self.assertEqual(aipy.quota_to_lingstones(aipy.FREE_DAILY_QUOTA), aipy.FREE_DAILY_LINGSHI)  # 500000 额度 = 100 灵石
        self.assertEqual(aipy.quota_to_lingstones(5000), 1.0)
        self.assertEqual(aipy.quota_to_lingstones(12_500), 2.5)
        self.assertEqual(aipy.quota_to_lingstones(0), 0.0)
        for bad in (-1, "100", None, True, float("nan"), float("inf")):
            with self.subTest(quota=bad), self.assertRaises(ValueError):
                aipy.quota_to_lingstones(bad)

    def test_checkin_window_0800_to_2200(self):
        is_open = aipy.checkin_window_open
        self.assertFalse(is_open(datetime(2026, 12, 26, 7, 59, 59)))
        self.assertTrue(is_open(datetime(2026, 12, 26, 8, 0, 0)))
        self.assertTrue(is_open(datetime(2026, 12, 26, 21, 59, 59)))
        self.assertFalse(is_open(datetime(2026, 12, 26, 22, 0, 0)))
        self.assertFalse(is_open(datetime(2026, 12, 26, 23, 30, 0)))
        self.assertFalse(is_open(datetime(2026, 12, 26, 0, 0, 0)))
        # 带时区输入按 UTC+8 换算：00:30Z = 08:30（UTC+8）开放；14:30Z = 22:30 已关闭
        self.assertTrue(is_open(datetime(2026, 12, 26, 0, 30, tzinfo=timezone.utc)))
        self.assertFalse(is_open(datetime(2026, 12, 26, 14, 30, tzinfo=timezone.utc)))
        status = aipy.checkin_window_status(datetime(2026, 12, 26, 12, 0, 0))
        self.assertEqual((status["start"], status["end"], status["open"]), ("08:00", "22:00", True))
        self.assertFalse(status["end_inclusive"])

    def test_entry_reported_only_on_windows(self):
        # 社区实测仅覆盖 Windows 客户端；macOS/信创只报告有客户端，通用 Linux 未确认
        self.assertTrue(aipy.entry_reported_on("win32"))
        for platform in ("darwin", "linux", "", None):
            self.assertFalse(aipy.entry_reported_on(platform))

    def test_guard_stops_when_window_closed_or_platform_unconfirmed(self):
        plan = aipy.plan_action
        self.assertEqual(plan("need_captcha"), aipy.ACTION_STOP_NEED_CAPTCHA)
        ok = dict(pending_login=False, calibrated=True, window_open=True, platform_confirmed=True)
        self.assertEqual(plan("claimable", dry_run=True, **ok), aipy.ACTION_WOULD_CLAIM)
        self.assertEqual(plan("claimable", dry_run=False, **ok), aipy.ACTION_CLICK_ONCE)
        for dry_run in (True, False):
            # 签到时段未开放（8:00-22:00 之外）：即使识别为可领且已校准也不点击
            self.assertEqual(
                plan("claimable", dry_run=dry_run, pending_login=False, calibrated=True, window_open=False, platform_confirmed=True),
                aipy.ACTION_STOP_WINDOW_CLOSED,
            )
            # 当前平台入口未确认（如通用 Linux）：不点击
            self.assertEqual(
                plan("claimable", dry_run=dry_run, pending_login=False, calibrated=True, window_open=True, platform_confirmed=False),
                aipy.ACTION_STOP_PLATFORM_UNCONFIRMED,
            )
        self.assertEqual(plan("claimable", pending_login=False, window_open=True, platform_confirmed=True), aipy.ACTION_STOP_UNKNOWN)
        self.assertEqual(plan("unknown", **ok), aipy.ACTION_STOP_UNKNOWN)
        self.assertEqual(plan("claimed", **ok), aipy.ACTION_STOP_ALREADY_CLAIMED)
        self.assertEqual(plan("claimable", already_clicked=True, **ok), aipy.ACTION_STOP_NO_RETRY)

    def test_claim_always_unknown_without_gui_or_local_data(self):
        platform = launcher.platform_key()

        def check(detail):
            self.assertEqual(detail["source_level"], "community_unverified")
            self.assertFalse(detail["source_verified"])
            self.assertTrue(detail["pending_install"])
            self.assertFalse(detail["client_installed_locally"])
            self.assertEqual(detail["unit"], "灵石")
            self.assertEqual(detail["checkin_window"]["open"], window["open"])
            self.assertEqual(detail["platform"], platform)
            self.assertEqual(detail["platform_entry_confirmed"], aipy.entry_reported_on(platform))
            self.assertTrue(detail["token_extraction_prohibited"])
            self.assertEqual(detail["method_policy"], "ui_recognition_only")

        if platform == "linux":
            # 本机为通用 Linux：客户端未确认、入口未确认
            self.assertFalse(aipy.entry_reported_on(platform))
        # 时段开放 / 已关闭：pending login 下结果不变（不依赖运行时刻）
        for window in ({"open": True, "start": "08:00", "end": "22:00"}, {"open": False, "start": "08:00", "end": "22:00"}):
            with self.subTest(window=window), mock.patch.object(aipy, "checkin_window_status", return_value=window):
                self.assert_claim_is_inert(self.adapter, aipy.ACTION_STOP_NEED_LOGIN, check)


if __name__ == "__main__":
    unittest.main()
