"""ZCode Weekend Build 适配器离线测试：批次时间窗（Asia/Shanghai）、客户端日志已领证据、字符串表文案分类、
状态机、防重复领取、绝不点击，以及 Hub/看板的批次型周期集成。

全部离线：不启动/不操作 ZCode GUI（UI 自动化入口被 patch 或使用内存后端），不读取真实客户端日志目录
（日志证据用临时目录里的脱敏 fixture），不读取任何凭据文件。
"""
from __future__ import annotations

import io
import itertools
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

try:
    from .helpers import discover, fixed_clock, freeze_clock, make_config, make_hub
except ImportError:  # pragma: no cover
    from helpers import discover, fixed_clock, freeze_clock, make_config, make_hub

discover()

from app import automation, screen  # noqa: E402
from app.adapters import ClaimStatus, adapter_ids, get_adapter, zcode  # noqa: E402
from app.cli import main  # noqa: E402
from app.config import EXAMPLE_CONFIG_FILE, DEFAULTS  # noqa: E402
from app.hub import Hub  # noqa: E402
from app.screen import WindowInfo  # noqa: E402

SH = zcode.ZCODE_TZ
RUN_UI = "app.adapters._ui.run_ui_claim"
# 2026-12-25 是周五、12-26 是周六、12-22 是周二
TUESDAY = datetime(2026, 12, 22, 9, 0, tzinfo=SH)
FRIDAY_2059 = datetime(2026, 12, 25, 20, 59, tzinfo=SH)
FRIDAY_2105 = datetime(2026, 12, 25, 21, 5, tzinfo=SH)
SAT_0005 = datetime(2026, 12, 26, 0, 5, tzinfo=SH)
SAT_1700 = datetime(2026, 12, 26, 17, 0, tzinfo=SH)
MON_0900 = datetime(2026, 12, 28, 9, 0, tzinfo=SH)  # 周一 09:00（2026-12-28）= 第一批 ends_at
SUNDAY_NOON = datetime(2026, 12, 27, 12, 0, tzinfo=SH)

# 第一批实测（脱敏）：2026-12-25 21:04:35 Asia/Shanghai 领取，ends_at = 2026-12-28 01:00 UTC
FIRST_STARTS_AT = int(FRIDAY_2105.replace(minute=4, second=35).timestamp())
FIRST_ENDS_AT = 1798419600
STATES = ("unknown", "claimable", "claimed", "need_login", "need_captcha", "sold_out", "unavailable", "success", "", None)


def _log_line(ts: str, payload: dict) -> str:
    """按 ZCode 桌面端日志的真实行格式构造一条 billing/balance 记录（标识符全部为测试占位）。"""
    body = {"balanceCount": 0, "code": 0, "payload": {"code": 0, "data": payload, "logid": "fixture"}, "success": True}
    return f"[{ts}] [info] [pid:1] [main] [host-log] (local-1) [host] [{ts}] [pid:2] [usage-stats] billing/balance 请求完成 {json.dumps(body, ensure_ascii=False)}"


def _plan(plan_id: str, starts_at: int, name: str = "ZCODE WEEKEND BUILD", grant: int = 100_000_000) -> dict:
    return {
        "user_plan_id": "upl_FIXTURE",
        "plan_id": plan_id,
        "name": name,
        "status": "active",
        "starts_at": starts_at,
        "ends_at": FIRST_ENDS_AT,
        "entitlements": [
            {"entitlement_id": "ent_FIXTURE", "show_name": "GLM-5.4", "meter": "model_usage", "unit_type": "token",
             "capabilities": ["model:glm-5.4"], "grant_units": grant, "period": "one_time", "effective_at": starts_at + 6925}
        ],
    }


FIRST_PLAN = _plan("zcode-v3-start-plan-1225-fixture", FIRST_STARTS_AT)
SECOND_PLAN = _plan("zcode-v3-start-plan-1226-fixture", int(SAT_0005.timestamp()))
OTHER_PLAN = _plan("zcode-v3-coding-plan-fixture", FIRST_STARTS_AT, name="ZCODE PRO CODING PLAN", grant=500)


class ZcodeTimeWindowTests(unittest.TestCase):
    def test_to_shanghai_converts_utc_and_treats_naive_as_shanghai(self):
        utc = datetime(2026, 12, 25, 13, 0, tzinfo=timezone.utc)  # 周五 13:00 UTC = 21:00 上海
        self.assertEqual(zcode.to_shanghai(utc).isoformat(), "2026-12-25T21:00:00+08:00")
        naive = datetime(2026, 12, 25, 20, 59)
        self.assertEqual(zcode.to_shanghai(naive).isoformat(), "2026-12-25T20:59:00+08:00")

    def test_before_friday_21_batch(self):
        # 周五 20:59（Asia/Shanghai）：下一批是今晚 21:00（60 秒后）
        info = zcode.evaluate_time_window(FRIDAY_2059)
        self.assertEqual(info["timezone"], "Asia/Shanghai")
        self.assertEqual(info["next_batch"], "周五 21:00 批次")
        self.assertEqual(info["next_batch_at"], "2026-12-25T21:00:00+08:00")
        self.assertEqual(info["seconds_until_next_batch"], 60)
        self.assertEqual(info["latest_batch"], "周六 00:00 批次")
        self.assertEqual(info["latest_batch_at"], "2026-12-19T00:00:00+08:00")

    def test_exactly_friday_21_starts_first_batch(self):
        info = zcode.evaluate_time_window(datetime(2026, 12, 25, 21, 0, tzinfo=SH))
        self.assertEqual(info["latest_batch"], "周五 21:00 批次")
        self.assertEqual(info["latest_batch_at"], "2026-12-25T21:00:00+08:00")
        self.assertEqual(info["seconds_since_latest_batch"], 0)
        self.assertEqual(info["next_batch"], "周六 00:00 批次")
        self.assertEqual(info["seconds_until_next_batch"], 3 * 3600)

    def test_utc_friday_13_is_friday_21_in_shanghai(self):
        info = zcode.evaluate_time_window(datetime(2026, 12, 25, 13, 0, tzinfo=timezone.utc))
        self.assertEqual(info["now"], "2026-12-25T21:00:00+08:00")
        self.assertEqual(info["latest_batch"], "周五 21:00 批次")
        self.assertEqual(info["next_batch"], "周六 00:00 批次")

    def test_saturday_00_starts_second_batch(self):
        info = zcode.evaluate_time_window(datetime(2026, 12, 26, 0, 0))
        self.assertEqual(info["latest_batch"], "周六 00:00 批次")
        self.assertEqual(info["latest_batch_at"], "2026-12-26T00:00:00+08:00")
        self.assertEqual(info["seconds_since_latest_batch"], 0)
        self.assertEqual(info["next_batch"], "周五 21:00 批次")
        self.assertEqual(info["next_batch_at"], "2027-01-01T21:00:00+08:00")

    def test_weekend_build_constants(self):
        self.assertEqual(zcode.WEEKEND_BUILD_TOKEN_AMOUNT, 100_000_000)
        self.assertEqual(zcode.WEEKEND_BUILD_VALIDITY_EXAMPLE, "2026-12-28 01:00")
        # 日志证据：ends_at=1798419600 是 2026-12-28 01:00 UTC，即 Asia/Shanghai 09:00（不是上海 01:00）
        self.assertEqual(datetime.fromtimestamp(FIRST_ENDS_AT, timezone.utc).isoformat(), "2026-12-28T01:00:00+00:00")
        self.assertEqual(datetime.fromtimestamp(FIRST_ENDS_AT, SH).isoformat(), "2026-12-28T09:00:00+08:00")
        # 截止时刻 = 第一批计划的 ends_at（周一 09:00 上海）
        self.assertEqual(zcode.activity_end(zcode.latest_batch(FRIDAY_2105)), MON_0900)
        self.assertEqual(zcode.activity_end(zcode.latest_batch(SAT_1700)), MON_0900)
        self.assertEqual(MON_0900, datetime.fromtimestamp(FIRST_ENDS_AT, SH))

    def test_window_open_boundaries(self):
        closed = (TUESDAY, FRIDAY_2059, MON_0900, MON_0900 + timedelta(seconds=1), datetime(2027, 1, 4, 9, 0, tzinfo=SH))
        open_ = (datetime(2026, 12, 25, 21, 0, tzinfo=SH), FRIDAY_2105, datetime(2026, 12, 25, 23, 59, 59, tzinfo=SH), SAT_0005, SAT_1700, SUNDAY_NOON, MON_0900 - timedelta(seconds=1))
        for moment in closed:
            with self.subTest(moment=moment):
                self.assertFalse(zcode.is_window_open(moment))
                self.assertFalse(zcode.evaluate_time_window(moment)["window_open"])
        for moment in open_:
            with self.subTest(moment=moment):
                self.assertTrue(zcode.is_window_open(moment))
                self.assertTrue(zcode.evaluate_time_window(moment)["window_open"])
        self.assertEqual(zcode.evaluate_time_window(SAT_1700)["activity_ends_at"], "2026-12-28T09:00:00+08:00")  # = 第一批 ends_at

        self.assertEqual(zcode.evaluate_time_window(SAT_1700)["latest_batch_id"], "saturday_00")

    def test_claim_period_is_batch_window_in_hub_local_time(self):
        adapter = get_adapter("zcode")
        start, end = adapter.claim_period(datetime(2026, 12, 26, 17, 0))
        self.assertEqual((start, end), (datetime(2026, 12, 26, 0, 0), datetime(2027, 1, 1, 21, 0)))
        self.assertIsNone(start.tzinfo)
        start, end = adapter.claim_period(datetime(2026, 12, 25, 21, 30))
        self.assertEqual((start, end), (datetime(2026, 12, 25, 21, 0), datetime(2026, 12, 26, 0, 0)))
        self.assertTrue(adapter.window_open(datetime(2026, 12, 26, 17, 0)))
        self.assertFalse(adapter.window_open(datetime(2026, 12, 22, 17, 0)))


class ZcodeEvidenceTests(unittest.TestCase):
    """客户端日志证据：只认 billing/balance 行，只读日期命名的 .log，只输出非敏感字段。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "logs"
        self.dir.mkdir()
        (self.dir / "2026-12-25.log").write_text(
            _log_line("2026-12-25 13:04:19.322", {"server_time": 1, "plans": [], "balances": []}) + "\n"
            + "[2026-12-25 13:04:35.808] [info] [zcode-host] [rpc:call] coding-plan-subscription.claimManualPlan OK (808.9ms)\n"
            + _log_line("2026-12-25 13:04:36.122", {"server_time": 2, "plans": [OTHER_PLAN, FIRST_PLAN], "balances": []}) + "\n"
            + "some unrelated line with Authorization: Bearer SHOULD-NOT-BE-PARSED\n",
            encoding="utf-8",
        )

    def test_parse_balance_record_only_accepts_that_line_type(self):
        good = _log_line("2026-12-25 13:04:36.122", {"plans": []})
        self.assertEqual(zcode.parse_balance_record(good)["code"], 0)
        for line in ("", "hello", "[..] [zcode-host] rpc claimManualPlan OK", "billing/balance 请求完成 {not json", "billing/balance 请求完成 [1,2]", "billing/balance 请求完成"):
            with self.subTest(line=line):
                self.assertIsNone(zcode.parse_balance_record(line))
        # 标志出现在 JSON 之后的畸形行不会被误读
        self.assertIsNone(zcode.parse_balance_record("{\"a\": 1} billing/balance 请求完成"))

    def test_weekend_build_plans_extract_only_non_sensitive_fields(self):
        record = zcode.parse_balance_record(_log_line("2026-12-25 13:04:36.122", {"plans": [FIRST_PLAN, OTHER_PLAN]}))
        plans = zcode.weekend_build_plans(record, FRIDAY_2105)
        self.assertEqual(len(plans), 1)  # 名称不含 weekend build 的计划被忽略
        plan = plans[0]
        self.assertEqual(plan["name"], "ZCODE WEEKEND BUILD")
        self.assertEqual(plan["status"], "active")
        self.assertEqual(plan["grant_units"], [100_000_000])
        self.assertEqual(plan["models"], ["GLM-5.4"])
        self.assertEqual(plan["starts_at"], "2026-12-25T21:04:35+08:00")
        self.assertEqual(plan["ends_at"], "2026-12-28T09:00:00+08:00")
        self.assertEqual([b["id"] for b in plan["batches"]], ["friday_21"])  # 两个信号指向同一批次，去重
        dumped = json.dumps(plans)
        for secret in ("upl_", "ent_", "user_plan_id", "entitlement_id", "capabilities", "effective_at"):
            self.assertNotIn(secret, dumped)

    def test_batch_attribution_uses_plan_id_date_and_starts_at(self):
        # plan_id 日期段：周五日期 → 周五 21:00 批；周六日期 → 周六 00:00 批
        self.assertEqual([b.batch_id for b in zcode.plan_batches(FIRST_PLAN, SAT_1700)], ["friday_21"])
        self.assertEqual([b.batch_id for b in zcode.plan_batches(SECOND_PLAN, SAT_1700)], ["saturday_00"])
        # 跨年：plan_id 只含月日，年份取离参考时间最近的一年
        new_year = {"plan_id": "zcode-v3-start-plan-0102-fixture", "starts_at": None}
        self.assertEqual([b.at for b in zcode.plan_batches(new_year, datetime(2027, 1, 2, 9, 0, tzinfo=SH))], [datetime(2027, 1, 2, tzinfo=SH)])
        self.assertEqual([b.at for b in zcode.plan_batches(new_year, datetime(2026, 12, 30, 9, 0, tzinfo=SH))], [datetime(2027, 1, 2, tzinfo=SH)])
        # 无法归入已知批次的日期（周三）与无法解析的值 → 无归属
        self.assertEqual(zcode.plan_batches({"plan_id": "zcode-v3-start-plan-1223-fixture"}, SAT_1700), [])
        self.assertEqual(zcode.plan_batches({"plan_id": "no-date-here", "starts_at": "abc"}, SAT_1700), [])
        self.assertEqual(zcode.plan_batches({"plan_id": None, "starts_at": None}, SAT_1700), [])
        # 只靠 starts_at 也能归属（plan_id 没有日期段时）
        self.assertEqual([b.batch_id for b in zcode.plan_batches({"plan_id": "x", "starts_at": int(SAT_0005.timestamp())}, SAT_1700)], ["saturday_00"])
        # 两个信号不一致时取并集（防重复领取宁可多判已领）
        both = {"plan_id": "zcode-v3-start-plan-1226-fixture", "starts_at": FIRST_STARTS_AT}
        self.assertEqual(sorted(b.batch_id for b in zcode.plan_batches(both, SAT_1700)), ["friday_21", "saturday_00"])

    def test_claimed_in_batch(self):
        friday = zcode.latest_batch(FRIDAY_2105)
        saturday = zcode.latest_batch(SAT_1700)
        self.assertTrue(zcode.claimed_in_batch(FIRST_PLAN, friday))
        self.assertFalse(zcode.claimed_in_batch(FIRST_PLAN, saturday))  # 已领第一批 ≠ 已领第二批
        self.assertTrue(zcode.claimed_in_batch(SECOND_PLAN, saturday))
        self.assertFalse(zcode.claimed_in_batch(None, friday))

    def test_read_plan_evidence_friday_claimed_saturday_not(self):
        friday = zcode.read_plan_evidence(self.dir, FRIDAY_2105)
        self.assertTrue(friday["available"])
        self.assertTrue(friday["current_batch_claimed"])
        self.assertEqual(friday["current_batch"]["id"], "friday_21")
        self.assertEqual(friday["record_at"], "2026-12-25 13:04:36.122")  # 日志行时间戳（机器本地时区）原样保留
        saturday = zcode.read_plan_evidence(self.dir, SAT_1700)
        self.assertFalse(saturday["current_batch_claimed"])
        self.assertEqual(saturday["current_batch"]["id"], "saturday_00")
        self.assertEqual([p["name"] for p in saturday["plans"]], ["ZCODE WEEKEND BUILD"])  # 计划仍在，但不属于当前批次

    def test_latest_record_wins(self):
        with (self.dir / "2026-12-26.log").open("a", encoding="utf-8") as fh:
            fh.write(_log_line("2026-12-26 00:06:00.000", {"server_time": 3, "plans": [FIRST_PLAN, SECOND_PLAN], "balances": []}) + "\n")
        self.assertTrue(zcode.read_plan_evidence(self.dir, SAT_1700)["current_batch_claimed"])
        self.assertEqual(len(zcode.read_plan_evidence(self.dir, SAT_1700)["plans"]), 2)
        with (self.dir / "2026-12-26.log").open("a", encoding="utf-8") as fh:
            fh.write(_log_line("2026-12-26 00:07:00.000", {"server_time": 4, "plans": [], "balances": []}) + "\n")
        self.assertFalse(zcode.read_plan_evidence(self.dir, SAT_1700)["current_batch_claimed"])  # 最新记录里计划已消失

    def test_only_dated_log_files_are_read(self):
        (self.dir / "credentials.json").write_text('{"token": "SECRET"}', encoding="utf-8")
        (self.dir / "credential-secret").write_text("SECRET", encoding="utf-8")
        (self.dir / "tasks-index.sqlite").write_bytes(b"\x00SECRET")
        (self.dir / "notes.log").write_text(_log_line("2026-12-26 00:00:00.000", {"plans": [SECOND_PLAN]}), encoding="utf-8")
        (self.dir / "2026-12-26.txt").write_text("SECRET", encoding="utf-8")
        opened: list[str] = []
        real_open = Path.open

        def recording_open(self, *args, **kwargs):
            opened.append(self.name)
            return real_open(self, *args, **kwargs)

        with mock.patch.object(Path, "open", recording_open):
            evidence = zcode.read_plan_evidence(self.dir, SAT_1700)
        self.assertEqual(opened, ["2026-12-25.log"])  # 凭据/数据库/非日期命名的文件一律不打开
        self.assertEqual(evidence["files_scanned"], 1)
        self.assertNotIn("SECRET", json.dumps(evidence))

    def test_read_only_never_writes(self):
        before = {p.name: p.read_bytes() for p in self.dir.iterdir()}
        zcode.read_plan_evidence(self.dir, SAT_1700)
        self.assertEqual({p.name: p.read_bytes() for p in self.dir.iterdir()}, before)

    def test_lookback_window_and_missing_dir(self):
        fresh = Path(self.tmp.name) / "fresh"
        fresh.mkdir()
        old = fresh / "2026-12-01.log"
        old.write_text(_log_line("2026-12-01 00:00:00.000", {"plans": [SECOND_PLAN]}), encoding="utf-8")
        skipped = zcode.read_plan_evidence(fresh, SAT_1700, lookback_days=10)  # 25 天前的日志不看
        self.assertEqual((skipped["available"], skipped["files_scanned"], skipped["current_batch_claimed"]), (False, 0, False))
        self.assertTrue(zcode.read_plan_evidence(fresh, SAT_1700, lookback_days=30)["current_batch_claimed"])
        (fresh / "2099-01-01.log").write_text(_log_line("2099-01-01 00:00:00.000", {"plans": [SECOND_PLAN]}), encoding="utf-8")
        old.unlink()
        future_only = zcode.read_plan_evidence(fresh, SAT_1700, lookback_days=30)  # 未来日期的日志不看
        self.assertEqual((future_only["available"], future_only["files_scanned"]), (False, 0))
        missing = zcode.read_plan_evidence(self.dir / "does-not-exist", SAT_1700)
        self.assertEqual((missing["available"], missing["current_batch_claimed"], missing["plans"]), (False, False, []))

    def test_default_log_dir_is_the_desktop_log_dir(self):
        with mock.patch.dict(os.environ, {"HOME": "/home/nobody"}):
            self.assertEqual(zcode.default_log_dir(), Path("/home/nobody/.zcode/v2/logs"))


class NoOcrBackend:
    """内存后端：不调用 xdotool/scrot，记录点击。"""

    def __init__(self, ocr_text: str | None = None, image: screen.PngImage | None = None):
        self.text = ocr_text
        self.image = image or screen.PngImage(1812, 727, bytearray(bytes((250, 250, 250)) * (1812 * 727)))
        self.window = WindowInfo("7", "ZCode", "zcode", 0, 0, self.image.width, self.image.height)
        self.clicks: list[tuple[float, float]] = []
        self.captures: list[Path] = []
        self.keys: list[str] = []

    def missing_tools(self):
        return []

    def find_window(self, profile):
        return self.window

    def activate_maximize(self, window_id):
        return self.window

    def window_geometry(self, window_id):
        return self.window

    def capture(self, path, win):
        self.captures.append(Path(path))
        return Path(path)

    def read_png(self, path):
        return self.image

    def ocr_text(self, image, region, langs):
        return self.text

    def click(self, win, rel_x, rel_y):
        self.clicks.append((rel_x, rel_y))
        return (round(rel_x * win.width), round(rel_y * win.height))

    def key(self, key):
        self.keys.append(key)

    def sleep(self, seconds):
        pass


class ZcodeStateMachineTests(unittest.TestCase):
    def test_plan_action_exhaustive(self):
        """穷举 state × dry_run × 全部门禁：只有「可领 + 时段开放 + 无已领证据 + 点击已校准 + 未点过」才可能点击。"""
        gates = ("window_is_open", "claimed_evidence", "click_calibrated")
        for values in itertools.product((True, False), repeat=len(gates)):
            kwargs = dict(zip(gates, values))
            # claimed_evidence=True 表示“已有已领证据”（拦截），与另两个门禁方向相反
            fully_cleared = kwargs["window_is_open"] and kwargs["click_calibrated"] and not kwargs["claimed_evidence"]
            for state in STATES:
                for dry_run in (True, False):
                    action = zcode.plan_action(state, dry_run=dry_run, **kwargs)
                    with self.subTest(state=state, dry_run=dry_run, **kwargs):
                        expected = zcode.ACTION_WOULD_CLAIM if dry_run else zcode.ACTION_CLICK_ONCE
                        if state == "claimable" and fully_cleared:
                            self.assertEqual(action, expected)
                        else:
                            self.assertNotIn(action, (zcode.ACTION_WOULD_CLAIM, zcode.ACTION_CLICK_ONCE))
        # 已点过一次后绝不再点，无论其它门禁如何
        for state in STATES:
            for dry_run in (True, False):
                self.assertEqual(zcode.plan_action(state, dry_run=dry_run, already_clicked=True, click_calibrated=True), zcode.ACTION_STOP_NO_RETRY)

    def test_plan_action_priority(self):
        f = zcode.plan_action
        self.assertEqual(f("claimable", click_calibrated=True, dry_run=True), zcode.ACTION_WOULD_CLAIM)
        self.assertEqual(f("claimable", click_calibrated=True), zcode.ACTION_CLICK_ONCE)
        self.assertEqual(f("claimable", click_calibrated=True, claimed_evidence=True), zcode.ACTION_STOP_ALREADY_CLAIMED)
        self.assertEqual(f("claimable", click_calibrated=True, window_is_open=False), zcode.ACTION_STOP_NOT_OPEN)
        self.assertEqual(f("claimable", click_calibrated=False), zcode.ACTION_STOP_CLICK_UNCALIBRATED)
        self.assertEqual(f(automation.STATE_CLAIMED, click_calibrated=True), zcode.ACTION_STOP_ALREADY_CLAIMED)
        self.assertEqual(f(automation.STATE_NEED_CAPTCHA, window_is_open=False), zcode.ACTION_STOP_NEED_CAPTCHA)
        self.assertEqual(f(automation.STATE_NEED_LOGIN), zcode.ACTION_STOP_NEED_LOGIN)
        for state in (automation.STATE_UNKNOWN, automation.STATE_SOLD_OUT, automation.STATE_UNAVAILABLE, "whatever", "", None):
            with self.subTest(state=state):
                self.assertEqual(f(state, click_calibrated=True), zcode.ACTION_STOP_UNKNOWN)

    def test_login_and_captcha_text_always_stop(self):
        for text in ("验证码校验失败，请重试。", "Captcha verification failed. Please try again.", "请输入验证码", "aliyunCaptcha-window"):
            with self.subTest(text=text):
                self.assertEqual(zcode.claim_state_from_text(text), automation.STATE_NEED_CAPTCHA)
                self.assertEqual(zcode.classify_claim_state(ocr_text=text), automation.STATE_NEED_CAPTCHA)
        for text in ("请先登录后再领取。", "Sign in before claiming this plan."):
            with self.subTest(text=text):
                self.assertEqual(zcode.classify_claim_state(ocr_text=text), automation.STATE_NEED_LOGIN)

    def test_uncalibrated_region_never_infers_states_from_text_or_pixels(self):
        # 按钮盒未校准：即使文本出现 Claim/Claimed，或传入像素统计，也一律 unknown（唯一的权威信号是日志证据）
        for text in ("Claim 1亿 GLM-5.4 tokens", "Claimed", "Weekend Build 领取", "Limited-time offer", "今日领取名额已用完。"):
            with self.subTest(text=text):
                self.assertEqual(zcode.classify_claim_state(ocr_text=text), automation.STATE_UNKNOWN)
        self.assertEqual(zcode.classify_claim_state(pixel_stats={"mean_luminance": 0.5}), automation.STATE_UNKNOWN)
        self.assertIsNone(zcode.resolve_claim_button_center(get_adapter("zcode").ui_profile, 1812, 727))

    def test_card_texts_from_client_string_table_classify_correctly_once_region_calibrated(self):
        """界面文案（来自已安装客户端字符串表）在校准了按钮盒之后按预期分类；没有一个会被判成可点击的 claimable。"""
        profile = automation.merge_profile(get_adapter("zcode").ui_profile, {"button": {"region": {"anchor": "bottom-left", "box": [0, -200, 400, -40]}}})
        cases = {
            "claimed": zcode.CARD_TEXTS["already_claimed"] + zcode.CARD_TEXTS["success"] + ("Start Plan is ready to use.", "Start Plan 已可使用。"),
            "sold_out": zcode.CARD_TEXTS["sold_out"] + ("今日领取名额已用完，请明天再来。", "Today's claim quota has been exhausted. Please try again tomorrow."),
            "unavailable": zcode.CARD_TEXTS["unavailable"],
            "need_login": zcode.CARD_TEXTS["login_required"],
            "need_captcha": zcode.CARD_TEXTS["captcha"],
        }
        for expected, texts in cases.items():
            for text in texts:
                with self.subTest(expected=expected, text=text):
                    self.assertEqual(zcode.classify_claim_state(ocr_text=text, profile=profile), expected)
        # 横幅本身（标签 + 副标题 + 按钮「领取 / Claim」）判为可领
        for text in ("Limited-time offer\nGLM-5.4 one-time bonus\nClaim", "限时可领取\nGLM-5.4 一次性额度\n领取", zcode.CARD_TEXTS["banner"]["claim"][1]):
            with self.subTest(text=text):
                self.assertEqual(zcode.classify_claim_state(ocr_text=text, profile=profile), automation.STATE_CLAIMABLE)
        # 确认弹窗文案不构成“已领”，也不会被判成可领（“开始体验”不是领取按钮）
        self.assertEqual(zcode.classify_claim_state(ocr_text="Starts\nValid until\nStart using", profile=profile), automation.STATE_UNKNOWN)

    def test_card_texts_document_the_weekend_card_entry(self):
        banner = zcode.CARD_TEXTS["banner"]
        self.assertEqual(banner["claim"], ("领取", "Claim"))
        self.assertEqual(banner["tag"], ("限时可领取", "Limited-time offer"))
        self.assertEqual(zcode.CARD_TEXTS["confirm"], ("开始体验", "Start using"))  # 真实领取是两步点击
        adapter = get_adapter("zcode")
        for needle in ("Weekend Build", "左下角", "重启 ZCode", "有效期", "开始体验", "领取 / Claim"):
            self.assertIn(needle, " ".join(adapter.claim_steps))


class ZcodeClaimFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.adapter = get_adapter("zcode")
        self.log_dir = Path(self.tmp.name) / "logs"
        self.log_dir.mkdir()
        self.config = {"ui_profile": {"evidence": {"log_dir": str(self.log_dir)}}}

    def _at(self, moment: datetime):
        patcher = mock.patch.object(zcode.ZcodeAdapter, "clock", lambda self: moment)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write(self, *plans):
        (self.log_dir / "2026-12-25.log").write_text(_log_line("2026-12-25 13:04:36.122", {"plans": list(plans)}), encoding="utf-8")

    def test_outside_window_is_not_open_without_touching_gui_or_logs(self):
        self._at(TUESDAY)
        with mock.patch(RUN_UI, side_effect=AssertionError("时段外不得触发 UI 自动化")) as called, mock.patch(
            "app.adapters.zcode.read_plan_evidence", side_effect=AssertionError("时段外不得读取日志")
        ), mock.patch("app.adapters.zcode.ZcodeAdapter.launch", side_effect=AssertionError("不得启动 ZCode GUI")):
            for dry_run in (True, False):
                with self.subTest(dry_run=dry_run):
                    outcome = self.adapter.claim(dry_run=dry_run, tool_config=self.config, screenshot_dir=self.tmp.name)
                    self.assertIs(outcome.status, ClaimStatus.NOT_OPEN)
                    self.assertFalse(outcome.detail["clicked"])
                    self.assertEqual(outcome.detail["planned_action"], zcode.ACTION_STOP_NOT_OPEN)
                    self.assertEqual(outcome.detail["screenshots"], [])
                    self.assertIn("不在可领取时段", outcome.message)
                    self.assertIn("周五 21:00", outcome.message)

    def test_log_evidence_of_claimed_batch_short_circuits_without_gui(self):
        self._at(FRIDAY_2105)
        self._write(FIRST_PLAN)
        with mock.patch(RUN_UI, side_effect=AssertionError("已有已领证据：不得操作 GUI")) as called, mock.patch(
            "app.adapters.zcode.ZcodeAdapter.launch", side_effect=AssertionError("不得启动 ZCode GUI")
        ):
            for dry_run in (True, False):
                with self.subTest(dry_run=dry_run):
                    outcome = self.adapter.claim(dry_run=dry_run, tool_config=self.config, screenshot_dir=self.tmp.name)
                    self.assertIs(outcome.status, ClaimStatus.ALREADY_CLAIMED)
                    self.assertTrue(outcome.ok)
                    self.assertFalse(outcome.detail["clicked"])
                    self.assertEqual(outcome.detail["method"], "log_evidence")
                    self.assertEqual(outcome.detail["recognized"], automation.STATE_CLAIMED)
                    self.assertEqual(outcome.detail["planned_action"], zcode.ACTION_STOP_ALREADY_CLAIMED)
                    self.assertEqual(outcome.detail["screenshots"], [])
                    self.assertIn("周五 21:00 批次", outcome.message)
                    self.assertIn("GLM-5.4 100,000,000 tokens", outcome.message)
                    self.assertIn("2026-12-28T09:00:00+08:00", outcome.message)
        # 第二批（周六）未被第一批的已领记录覆盖：仍需巡检
        self._at(SAT_1700)
        with mock.patch(RUN_UI, return_value=automation.UiOutcome(automation.STATE_UNKNOWN, "无法可靠识别领取状态（unknown），已停止且未点击")) as called:
            outcome = self.adapter.claim(dry_run=False, tool_config=self.config, screenshot_dir=self.tmp.name)
        self.assertIs(outcome.status, ClaimStatus.UNKNOWN)
        self.assertEqual(called.call_count, 1)
        self.assertTrue(called.call_args.kwargs["dry_run"] is True)  # 真实调用也只识别
        self.assertFalse(outcome.detail["evidence"]["current_batch_claimed"])

    def test_evidence_can_be_disabled_by_config(self):
        self._at(FRIDAY_2105)
        self._write(FIRST_PLAN)
        config = {"ui_profile": {"evidence": {"enabled": False, "log_dir": str(self.log_dir)}}}
        with mock.patch(RUN_UI, return_value=automation.UiOutcome(automation.STATE_UNKNOWN, "unknown，未点击")) as called:
            outcome = self.adapter.claim(dry_run=True, tool_config=config, screenshot_dir=self.tmp.name)
        self.assertIs(outcome.status, ClaimStatus.UNKNOWN)
        self.assertEqual(called.call_count, 1)
        self.assertFalse(outcome.detail["evidence"]["available"])

    def test_ui_pass_is_always_recognition_only_and_never_clicks(self):
        self._at(SAT_1700)
        for ui_state, expected, dry_run in (
            (automation.STATE_WOULD_CLAIM, ClaimStatus.WOULD_CLAIM, True),
            (automation.STATE_WOULD_CLAIM, ClaimStatus.UNKNOWN, False),
            (automation.STATE_CLAIMED, ClaimStatus.ALREADY_CLAIMED, False),
            (automation.STATE_SOLD_OUT, ClaimStatus.UNKNOWN, False),
            (automation.STATE_UNAVAILABLE, ClaimStatus.UNKNOWN, False),
            (automation.STATE_NEED_LOGIN, ClaimStatus.NEED_LOGIN, False),
            (automation.STATE_NEED_CAPTCHA, ClaimStatus.NEED_CAPTCHA, False),
            (automation.STATE_UNKNOWN, ClaimStatus.UNKNOWN, True),
            (automation.STATE_ERROR, ClaimStatus.ERROR, False),
        ):
            with self.subTest(ui_state=ui_state, dry_run=dry_run):
                outcome_ui = automation.UiOutcome(ui_state, "界面识别结果", {"method": "ocr", "screenshots": ["s-pre.png"], "clicked": False})
                with mock.patch(RUN_UI, return_value=outcome_ui) as called, mock.patch(
                    "app.adapters.zcode.ZcodeAdapter.launch", side_effect=AssertionError("不得启动 ZCode GUI")
                ):
                    outcome = self.adapter.claim(dry_run=dry_run, tool_config=self.config, screenshot_dir=self.tmp.name)
                self.assertIs(outcome.status, expected)
                self.assertEqual(called.call_count, 1)
                self.assertTrue(called.call_args.kwargs["dry_run"] is True)  # 无论真实调用还是 dry-run：只识别
                self.assertFalse(outcome.detail["clicked"])
                self.assertEqual(outcome.detail["attempts"], 1)
                self.assertNotIn(zcode.ACTION_CLICK_ONCE, outcome.detail["planned_action"])
                if ui_state == automation.STATE_WOULD_CLAIM and not dry_run:
                    self.assertTrue(outcome.detail["pending_click_calibration"])
                    self.assertIn("手动领取", outcome.message)
                if ui_state == automation.STATE_SOLD_OUT:
                    self.assertEqual(outcome.detail["state"], automation.STATE_SOLD_OUT)

    def test_real_run_ui_claim_flow_with_offline_backend_never_clicks(self):
        # 不 patch run_ui_claim：用内存后端走真实巡检流程（无导航步骤、按钮盒未校准）→ unknown、零点击
        self._at(SAT_1700)
        for ocr_text in (None, "Limited-time offer\nClaim", "Claimed", "今日领取名额已用完。"):
            with self.subTest(ocr_text=ocr_text):
                for dry_run in (True, False):
                    backend = NoOcrBackend(ocr_text=ocr_text)
                    outcome = self.adapter.claim(dry_run=dry_run, tool_config=self.config, screenshot_dir=self.tmp.name, backend=backend)
                    self.assertIs(outcome.status, ClaimStatus.UNKNOWN)  # 按钮盒未校准：任何文案都不推断状态
                    self.assertFalse(outcome.detail["clicked"])
                    self.assertEqual(backend.clicks, [])  # 零点击
                    self.assertEqual(backend.keys, [])
                    self.assertEqual(len(backend.captures), 2)  # pre + state 截图留作后续校准样本
                    self.assertEqual(outcome.detail["attempts"], 1)

    def test_even_a_calibrated_region_cannot_make_the_adapter_click(self):
        # 即使用户在 config 里强行校准按钮盒并打开 allow_claim_click：界面巡检仍是只识别模式，绝不点击
        self._at(SAT_1700)
        region = {"anchor": "bottom-left", "box": [40, -160, 260, -110]}
        config = {"ui_profile": {"allow_claim_click": True, "button": {"region": region, "pixel": {"claimable": {"max_luminance": 0.99}}}}}
        backend = NoOcrBackend(ocr_text="Limited-time offer\nClaim")
        outcome = self.adapter.claim(dry_run=False, tool_config=config, screenshot_dir=self.tmp.name, backend=backend)
        self.assertIs(outcome.status, ClaimStatus.UNKNOWN)
        self.assertTrue(outcome.detail["pending_click_calibration"])
        self.assertFalse(outcome.detail["clicked"])
        self.assertEqual(backend.clicks, [])  # 两步点击路径未校准：仍不点击

    def test_window_missing_reports_unknown_without_retry(self):
        self._at(SAT_1700)
        backend = NoOcrBackend()
        backend.find_window = lambda profile: None
        with mock.patch("app.adapters.zcode.ZcodeAdapter.launch", return_value=mock.Mock(ok=False, message="未配置启动命令")) as launch:
            outcome = self.adapter.claim(dry_run=False, tool_config=self.config, screenshot_dir=self.tmp.name, backend=backend)
        self.assertIs(outcome.status, ClaimStatus.ERROR)
        self.assertFalse(outcome.detail["clicked"])
        self.assertEqual(outcome.detail["attempts"], 1)
        self.assertEqual(launch.call_count, 1)

    def test_captcha_text_in_pre_shot_stops_before_anything_else(self):
        self._at(SAT_1700)
        backend = NoOcrBackend(ocr_text="验证码校验失败，请重试。")
        outcome = self.adapter.claim(dry_run=False, tool_config=self.config, screenshot_dir=self.tmp.name, backend=backend)
        self.assertIs(outcome.status, ClaimStatus.NEED_CAPTCHA)
        self.assertFalse(outcome.detail["clicked"])
        self.assertEqual(len(backend.captures), 1)  # 仅 pre 图


class ZcodeHubIntegrationTests(unittest.TestCase):
    """看板/CLI 的批次型周期：本轮 = 当前批次；未开放不提醒、不算错误；日志证据自动记录领取。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log_dir = Path(self.tmp.name) / "logs"
        self.log_dir.mkdir()

    def _hub(self, now: str, **overrides):
        return make_hub(self.tmp.name, now=now, tools={"zcode": {"ui_profile": {"evidence": {"log_dir": str(self.log_dir)}}}}, **overrides)

    def test_status_is_batch_aware(self):
        saturday = self._hub("2026-12-26T17:00:00").status("zcode")
        self.assertTrue(saturday["window_open"])
        self.assertEqual(saturday["period_kind"], "batch")
        self.assertEqual(saturday["period_start"], "2026-12-26T00:00:00")
        self.assertEqual(saturday["period_end"], "2027-01-01T21:00:00")
        self.assertEqual(saturday["next_claim_at"], "2026-12-26T17:00:00")  # 现在可领
        self.assertIn("1 亿", saturday["amount_label"])
        tuesday = self._hub("2026-12-22T09:00:00").status("zcode")
        self.assertFalse(tuesday["window_open"])
        self.assertEqual(tuesday["next_claim_at"], "2026-12-25T21:00:00")  # 等下一批次
        self.assertEqual(tuesday["period_start"], "2026-12-19T00:00:00")
        # 每日工具不受影响
        workbuddy = self._hub("2026-12-26T17:00:00").status("workbuddy")
        self.assertEqual(workbuddy["period_kind"], "daily")
        self.assertIsNone(workbuddy["window_open"])
        self.assertEqual(workbuddy["next_claim_at"], "2026-12-26T17:00:00")

    def test_claim_in_one_batch_does_not_mark_the_other_batch(self):
        hub = self._hub("2026-12-25T21:30:00")
        hub.mark_claimed("zcode", source="web")
        self.assertTrue(hub.status("zcode")["claimed"])
        saturday = hub.status("zcode", now=fixed_clock("2026-12-26T17:00:00")())
        self.assertFalse(saturday["claimed"])  # 周六 00:00 新批次：第一批的记录不算
        self.assertEqual(saturday["last_claim_at"], "2026-12-25T21:30:00")
        saturday_hub = make_hub(self.tmp.name, now="2026-12-26T17:00:00")  # 同一数据文件的新实例（周六时钟）
        saturday_hub.mark_claimed("zcode", source="web")  # 周六批次
        self.assertTrue(saturday_hub.status("zcode", now=fixed_clock("2026-12-28T08:00:00")())["claimed"])  # 同一批次内一直算已领
        self.assertEqual(len(saturday_hub.store.claims("zcode")), 2)

    def test_batch_reminders_fire_once_per_batch_and_not_on_weekdays(self):
        hub = self._hub("2026-12-25T21:00:00")
        due = {r.tool_id: r for r in hub.due_reminders()}
        self.assertIn("zcode", due)  # 周五 21:00 批次开始
        self.assertIn("Weekend Build", due["zcode"].message)
        self.assertEqual(due["zcode"].due_at, "2026-12-25T21:00:00")
        fired = hub.check_and_remind()
        self.assertEqual(sorted(r.tool_id for r in fired if r.tool_id == "zcode"), ["zcode"])
        # 同一批次内不再提醒
        for now in ("2026-12-25T22:00:00", "2026-12-25T23:59:59"):
            self.assertEqual([r.tool_id for r in hub.check_and_remind(now=fixed_clock(now)()) if r.tool_id == "zcode"], [], now)
        # 周六 00:00 第二批开始：再提醒一次；之后同一批次内不再提醒
        saturday = [r for r in hub.check_and_remind(now=fixed_clock("2026-12-26T00:00:00")()) if r.tool_id == "zcode"]
        self.assertEqual(len(saturday), 1)
        for now in ("2026-12-26T00:00:01", "2026-12-26T10:05:00", "2026-12-27T12:00:00"):
            self.assertEqual([r.tool_id for r in hub.check_and_remind(now=fixed_clock(now)()) if r.tool_id == "zcode"], [], now)
        # 工作日（不在时段）从不提醒
        weekday = make_hub(Path(self.tmp.name) / "weekday", now="2026-12-22T10:05:00")
        self.assertEqual([r.tool_id for r in weekday.due_reminders() if r.tool_id == "zcode"], [])
        self.assertEqual(sorted(r.tool_id for r in weekday.due_reminders()), ["qoder-cn", "trae-cn", "workbuddy"])

    def test_remind_per_tool_override_still_wins(self):
        hub = self._hub("2026-12-26T17:00:00", schedule={"remind_per_tool": {"zcode": "17:30"}})
        info = hub.schedule_info()
        item = next(i for i in info["items"] if i["id"] == "zcode")
        self.assertEqual(item["remind_at"], "17:30")
        self.assertEqual(item["next_reminder_at"], "2026-12-26T17:30:00")

    def test_hub_claim_short_circuits_on_store_record(self):
        hub = self._hub("2026-12-25T21:30:00")
        hub.mark_claimed("zcode", source="web")
        with mock.patch.object(zcode.ZcodeAdapter, "claim", side_effect=AssertionError("本轮已领：不得调用适配器")):
            outcome = hub.claim("zcode")
        self.assertIs(outcome.status, ClaimStatus.ALREADY_CLAIMED)

    def test_hub_claim_not_open_writes_nothing(self):
        hub = self._hub("2026-12-22T09:00:00")
        with mock.patch.object(zcode.ZcodeAdapter, "clock", lambda self: TUESDAY):
            outcome = hub.claim("zcode")
        self.assertIs(outcome.status, ClaimStatus.NOT_OPEN)
        self.assertIsNone(hub.status("zcode")["attention"])
        self.assertEqual(hub.store.claims("zcode"), [])
        self.assertEqual(hub.store.events(), [])

    def test_log_evidence_records_auto_claim_and_clears_attention(self):
        hub = self._hub("2026-12-25T21:30:00")
        hub.store.set_attention("zcode", {"reason": "unknown", "message": "请手动确认"})
        (self.log_dir / "2026-12-25.log").write_text(_log_line("2026-12-25 13:04:36.122", {"plans": [FIRST_PLAN]}), encoding="utf-8")
        with mock.patch.object(zcode.ZcodeAdapter, "clock", lambda self: datetime(2026, 12, 25, 21, 30, tzinfo=SH)), mock.patch(
            RUN_UI, side_effect=AssertionError("已有已领证据：不得操作 GUI")
        ):
            outcome = hub.claim("zcode")
        self.assertIs(outcome.status, ClaimStatus.ALREADY_CLAIMED)
        self.assertEqual(hub.store.claims("zcode"), [{"claimed_at": "2026-12-25T21:30:00", "source": "auto"}])
        self.assertIsNone(hub.status("zcode")["attention"])
        self.assertEqual(hub.store.events()[0]["code"], "auto_already_claimed")
        self.assertIn("未重复点击", hub.store.events()[0]["message"])

    def test_click_ledger_applies_to_zcode_too(self):
        # 正常路径下 zcode 适配器永不点击（detail.clicked 恒为 False）；这里直接模拟适配器报告了一次点击
        hub = self._hub("2026-12-25T21:30:00")
        from app.adapters import ClaimOutcome

        seen = []

        def fake_claim(self, *, dry_run, **kwargs):
            seen.append(dry_run)
            if len(seen) == 1:
                return ClaimOutcome(ClaimStatus.ERROR, "已点击一次但未验证", {"clicked": True})
            return ClaimOutcome(ClaimStatus.WOULD_CLAIM, "界面仍显示可领取", {"clicked": False})

        with mock.patch.object(zcode.ZcodeAdapter, "claim", fake_claim):
            first = hub.claim("zcode")
            second = hub.claim("zcode")
        self.assertIs(first.status, ClaimStatus.ERROR)
        self.assertEqual(len(hub.store.clicks_since("zcode", "2026-12-25T21:00:00")), 1)
        self.assertEqual(seen, [False, True])  # 第二次只识别
        self.assertIs(second.status, ClaimStatus.UNKNOWN)
        self.assertTrue(second.detail["repeat_click_blocked"])

    def test_cli_status_and_steps_show_batch_semantics(self):
        root = Path(self.tmp.name) / "cli"
        env = {"AICH_CONFIG": str(root / "config.json"), "AICH_DATA_FILE": str(root / "data" / "credits.json"), "AICH_LOG_FILE": str(root / "app.log")}

        def run(*args):
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(out):
                return main(list(args)), out.getvalue()

        with mock.patch.dict(os.environ, env), mock.patch("webbrowser.open", return_value=True):
            with mock.patch.object(zcode.ZcodeAdapter, "clock", lambda self: TUESDAY):
                freeze = mock.patch("app.hub.now_local", return_value=TUESDAY.replace(tzinfo=None))
                freeze.start()
                try:
                    code, out = run("status")
                    self.assertIn("zcode", out)
                    self.assertIn("ZCode", out)
                    self.assertIn("未开放", out)
                    snapshot = json.loads(run("status", "--json")[1])
                    tool = next(t for t in snapshot["tools"] if t["id"] == "zcode")
                    self.assertFalse(tool["window_open"])
                    self.assertEqual(tool["next_claim_at"], "2026-12-25T21:00:00")
                    self.assertEqual(snapshot["summary"]["daily_total"], 250)  # tokens 不计入每日积分
                    code, out = run("claim", "zcode", "--json")
                    self.assertEqual(code, 0)  # not_open 不是错误
                    result = json.loads(out)["results"][0]
                    self.assertEqual(result["status"], "not_open")
                    self.assertFalse(result["detail"]["clicked"])
                    self.assertFalse((root / "data" / "credits.json").exists())  # 未开放不写 store
                finally:
                    freeze.stop()
            code, out = run("steps", "zcode")
            self.assertEqual(code, 0)
            self.assertIn("每批 1 亿", out)
            self.assertIn("领取 / Claim", out)
            self.assertIn("开始体验 / Start using", out)

    def test_dashboard_card_shows_closed_state_and_batch_amount(self):
        from app.page import render_page

        page = render_page(self._hub("2026-12-22T09:00:00").snapshot(), "tok")
        self.assertIn("未开放", page)
        self.assertIn("每批 1 亿 GLM-5.4 tokens", page)
        self.assertIn('data-countdown data-target="2026-12-25T21:00:00"', page)  # 下次批次
        page = render_page(self._hub("2026-12-26T17:00:00").snapshot(), "tok")
        self.assertNotIn('badge closed">未开放', page)  # 卡片不显示“未开放”徽标（筛选栏的选项文案里有这个词，属正常）
        self.assertIn("现在可领", page)

    def test_enabled_by_default_and_example_config(self):
        self.assertTrue(DEFAULTS["tools"]["zcode"]["enabled"])
        example = json.loads(EXAMPLE_CONFIG_FILE.read_text(encoding="utf-8"))
        self.assertTrue(example["tools"]["zcode"]["enabled"])
        self.assertEqual(example["tools"]["zcode"]["launch_command"], "/usr/bin/zcode")
        self.assertIn("zcode", adapter_ids())
        self.assertEqual([a.id for a in Hub(make_config(self.tmp.name)).adapters()], ["workbuddy", "qoder-cn", "trae-cn", "zcode"])
        # 仍可用 config 关闭
        hub = make_hub(self.tmp.name, tools={"zcode": {"enabled": False}})
        self.assertEqual([a.id for a in hub.adapters()], ["workbuddy", "qoder-cn", "trae-cn"])


if __name__ == "__main__":
    unittest.main()
