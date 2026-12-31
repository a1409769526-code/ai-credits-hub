"""可靠性与脱敏（2026-12-27 阶段 A）：重试 / 退避 / 抖动、时间预算、结构化错误分类、
锁等待、调度互斥、状态损坏恢复、日志与输出脱敏、通知投递。

全部离线：不启动 GUI、不调用 xdotool/scrot（子进程入口被 patch）、不执行真实领取、不读取客户端数据。
"""
from __future__ import annotations

import io
import json
import logging
import os
import random
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

try:
    from .helpers import discover, fixed_clock, freeze_clock, make_hub
except ImportError:  # pragma: no cover
    from helpers import discover, fixed_clock, freeze_clock, make_hub

discover()

from app import automation, screen  # noqa: E402
from app.adapters import ClaimOutcome, ClaimStatus  # noqa: E402
from app.cli import main  # noqa: E402
from app.config import DEFAULTS, deep_merge  # noqa: E402
from app.hub import ClaimLock, ClaimLockError, Hub, OpsLock  # noqa: E402
from app.log import setup_logging  # noqa: E402
from app.notify import NotifyConfigError, build_argv, run_notify  # noqa: E402
from app.redact import looks_secret, redact, redact_obj  # noqa: E402
from app.reliability import (  # noqa: E402
    ERROR_CODES,
    Category,
    RetryPolicy,
    attach_error,
    backoff_delay,
    classify_outcome,
    retry_call,
)
from app.store import MAX_RUNS, Store  # noqa: E402

RUN_UI = "app.adapters._ui.run_ui_claim"
DAY1 = "2026-12-22T09:00:00"


def ui(state: str, message: str = "结果", **detail) -> automation.UiOutcome:
    detail.setdefault("clicked", False)
    return automation.UiOutcome(state, message, detail)


# ---- 重试 / 退避 / 抖动 -----------------------------------------------------------
class RetryTests(unittest.TestCase):
    def test_backoff_is_exponential_capped_and_deterministic(self):
        policy = RetryPolicy(attempts=5, base_delay=1.0, max_delay=3.0, factor=2.0, jitter=0.0)
        self.assertEqual([backoff_delay(policy, n) for n in range(1, 6)], [1.0, 2.0, 3.0, 3.0, 3.0])
        seeded = backoff_delay(RetryPolicy(jitter=0.5), 1, rng=random.Random(42))
        self.assertEqual(seeded, backoff_delay(RetryPolicy(jitter=0.5), 1, rng=random.Random(42)))  # 同种子可复现

    def test_jitter_stays_within_bounds_and_never_negative(self):
        policy = RetryPolicy(base_delay=0.4, jitter=0.25)
        rng = random.Random(1)
        for _ in range(200):
            delay = backoff_delay(policy, 1, rng=rng)
            self.assertGreaterEqual(delay, 0.4 * 0.75 - 1e-9)
            self.assertLessEqual(delay, 0.4 * 1.25 + 1e-9)
        self.assertEqual(backoff_delay(policy, 0), 0.0)

    def test_policy_validation_and_config_fallback(self):
        with self.assertRaises(ValueError):
            RetryPolicy(attempts=0)
        with self.assertRaises(ValueError):
            RetryPolicy(jitter=1.0)
        self.assertEqual(RetryPolicy.from_config({"attempts": 4, "max_delay": 2}).attempts, 4)
        self.assertEqual(RetryPolicy.from_config({"attempts": "many"}), RetryPolicy())  # 非法取值回退默认

    def test_retry_call_retries_then_succeeds_and_records_delays(self):
        calls, slept = [], []

        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise OSError("busy")
            return "ok"

        result = retry_call(flaky, policy=RetryPolicy(attempts=4, base_delay=0.1, jitter=0.0), sleep=slept.append)
        self.assertTrue(result.ok)
        self.assertEqual((result.value, result.attempts), ("ok", 3))
        self.assertEqual(slept, [0.1, 0.2])

    def test_retry_call_gives_up_after_attempts(self):
        calls = []

        def always_fails():
            calls.append(1)
            raise OSError("down")

        result = retry_call(always_fails, policy=RetryPolicy(attempts=3, jitter=0.0), sleep=lambda s: None)
        self.assertFalse(result.ok)
        self.assertEqual((result.attempts, len(calls)), (3, 3))
        self.assertIsInstance(result.error, OSError)

    def test_non_retryable_exception_propagates_immediately(self):
        calls = []

        def bad():
            calls.append(1)
            raise ValueError("bug")

        with self.assertRaises(ValueError):
            retry_call(bad, policy=RetryPolicy(attempts=5), retry_on=(OSError,), sleep=lambda s: None)
        self.assertEqual(len(calls), 1)

    def test_total_budget_stops_retrying(self):
        clock = [0.0]
        calls = []

        def slow_fail():
            calls.append(1)
            clock[0] += 0.9
            raise OSError("slow")

        result = retry_call(slow_fail, policy=RetryPolicy(attempts=10, base_delay=0.5, budget=1.0, jitter=0.0), sleep=lambda s: clock.__setitem__(0, clock[0] + s), clock=lambda: clock[0])
        self.assertFalse(result.ok)
        self.assertLess(result.attempts, 10)  # 预算用尽后不再重试
        self.assertLessEqual(len(calls), 2)


# ---- 结构化错误分类 ----------------------------------------------------------------
class ErrorClassificationTests(unittest.TestCase):
    def test_every_code_has_category_and_label(self):
        for code, (category, retryable, label) in ERROR_CODES.items():
            with self.subTest(code=code):
                self.assertIn(category, {Category.OK, Category.AUTH, Category.RECOGNITION, Category.PRECONDITION, Category.ENVIRONMENT, Category.CONCURRENCY, Category.TERMINAL, Category.CONFIG, Category.STORAGE, Category.INTERNAL})
                self.assertIsInstance(retryable, bool)
                self.assertTrue(label)
        # 发生过点击的失败永远不可重试：没有任何“点击后”的码是 retryable
        for code in ("verify_failed", "click_failed"):
            self.assertFalse(classify_outcome("error", {"clicked": True, "reason_code": code}).retryable)

    def test_classification_table(self):
        cases = [
            ("success", {"clicked": True, "verified": True}, "ok"),
            ("already_claimed", {}, "ok"),
            ("would_claim", {}, "ok"),
            ("not_open", {}, "ok"),
            ("need_login", {}, "need_login"),
            ("need_captcha", {}, "need_captcha"),
            ("error", {"lock_skipped": True}, "lock_busy"),
            ("unknown", {"method": "navigation_guard"}, "navigation_guard"),
            ("unknown", {"method": "layout_guard"}, "layout_guard"),
            ("unknown", {"repeat_click_blocked": True}, "repeat_click_blocked"),
            ("unknown", {"state": "sold_out"}, "sold_out"),
            ("unknown", {"state": "unavailable"}, "unavailable"),
            ("unknown", {"state": "rate_limited"}, "rate_limited"),
            ("unknown", {"state": "unavailable", "ocr_excerpt": "Too Many Requests"}, "rate_limited"),
            ("unknown", {"pending_click_calibration": True}, "not_calibrated"),
            ("unknown", {"calibrated": False}, "not_calibrated"),
            ("error", {"clicked": True, "verified": False}, "verify_failed"),
            ("error", {"reason_code": "timeout"}, "timeout"),
            ("error", {"clicked": True, "reason_code": "timeout"}, "click_failed"),
            ("error", {"window_changed": {"stage": "导航点击"}}, "window_changed"),
            ("error", {}, "adapter_error"),
            ("unknown", {}, "unknown_state"),
        ]
        for status, detail, code in cases:
            with self.subTest(status=status, detail=detail):
                self.assertEqual(classify_outcome(status, detail).code, code)

    def test_classification_uses_message_when_no_explicit_code(self):
        self.assertEqual(classify_outcome("error", {}, "缺少本机依赖：xdotool, scrot").code, "tool_missing")
        self.assertEqual(classify_outcome("error", {}, "WorkBuddy 截图失败（scrot 未产出文件），已停止").code, "capture_failed")
        self.assertEqual(classify_outcome("error", {}, "WorkBuddy 本次流程超出时间预算 120 秒（领取点击前）").code, "timeout")
        self.assertEqual(classify_outcome("error", {}, "未找到 WorkBuddy 窗口，启动失败：boom").code, "launch_failed")
        self.assertEqual(classify_outcome("error", {}, "领取点击前窗口位置/尺寸已变化或窗口已关闭").code, "window_changed")
        self.assertEqual(classify_outcome("unknown", {}, "未找到 WorkBuddy 窗口（请先手动打开客户端后再试）").code, "window_not_found")

    def test_retryable_flag_only_for_pre_click_failures(self):
        self.assertTrue(classify_outcome("error", {"lock_skipped": True}).retryable)
        self.assertTrue(classify_outcome("error", {"reason_code": "timeout"}).retryable)
        self.assertTrue(classify_outcome("unknown", {"state": "rate_limited"}).retryable)
        self.assertFalse(classify_outcome("unknown", {"method": "layout_guard"}).retryable)
        self.assertFalse(classify_outcome("unknown", {}).retryable)

    def test_attach_error_writes_and_clears_detail(self):
        outcome = ClaimOutcome(ClaimStatus.ERROR, "另一个 claim 进程正在运行", {"lock_skipped": True})
        attach_error(outcome)
        self.assertEqual(outcome.detail["error"]["code"], "lock_busy")
        self.assertTrue(outcome.detail["error"]["retryable"])
        ok = ClaimOutcome(ClaimStatus.SUCCESS, "已点击领取并验证", {"clicked": True, "verified": True, "error": {"code": "stale"}})
        attach_error(ok)
        self.assertNotIn("error", ok.detail)


# ---- 锁等待 / 调度互斥 --------------------------------------------------------------
class LockWaitTests(unittest.TestCase):
    def setUp(self):
        if not sys.platform.startswith("linux"):
            self.skipTest("fcntl.flock 语义仅在 Linux 上验证")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lock_path = Path(self.tmp.name) / "claim.lock"

    def test_waiter_acquires_after_backoff_when_holder_releases(self):
        holder = ClaimLock(self.lock_path)
        holder.__enter__()
        clock, sleeps = [0.0], []

        def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            clock[0] += seconds
            holder.__exit__()  # 第一次退避后持有者释放

        waiter = ClaimLock(self.lock_path, wait_seconds=5.0, sleep=sleep, clock=lambda: clock[0])
        with waiter:
            self.assertTrue(True)
        self.assertEqual(waiter.attempts, 2)
        self.assertEqual(len(sleeps), 1)
        self.assertGreaterEqual(sleeps[0], 0.2 * 0.5)
        self.assertLessEqual(sleeps[0], 0.2 * 1.5)
        self.assertAlmostEqual(waiter.waited, sleeps[0])

    def test_waiter_gives_up_at_deadline_without_touching_gui(self):
        with ClaimLock(self.lock_path):  # 一直被占用
            hub = make_hub(self.tmp.name, now=DAY1, claim={"lock_wait_seconds": 1.0})
            sleeps = []
            hub._lock_sleep = sleeps.append
            with mock.patch(RUN_UI) as called:
                outcome = hub.claim("workbuddy")
            self.assertIs(outcome.status, ClaimStatus.ERROR)
            self.assertEqual(outcome.detail["error"]["code"], "lock_busy")
            self.assertTrue(outcome.detail["error"]["retryable"])
            self.assertEqual(outcome.detail["lock_attempts"], 12)  # int(1.0 / 0.1) + 2：等待总时长可控
            self.assertEqual(len(sleeps), 11)
            for delay in sleeps:  # 指数退避 0.2 × 1.5^(n-1) × (1 ± 50%)，封顶 max_delay × 1.5
                self.assertGreater(delay, 0)
                self.assertLessEqual(delay, 1.5 * 1.5 + 1e-9)
            called.assert_not_called()
            self.assertIsNone(hub.status("workbuddy")["attention"])  # 拿不到锁不算“需处理”
            self.assertEqual(hub.store.clicks_since("workbuddy", "2026-12-22T00:00:00"), [])

    def test_waiter_acquires_once_holder_finishes_and_short_circuits(self):
        # 另一个进程先领到：等锁的一方拿到锁后命中“本轮已领”短路，不再操作 GUI
        hub = make_hub(self.tmp.name, now=DAY1, claim={"lock_wait_seconds": 2.0})
        holder = ClaimLock(self.lock_path)
        holder.__enter__()
        hub._lock_sleep = lambda seconds: (hub.store.add_claim("workbuddy", DAY1, "auto"), holder.__exit__())
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_CLAIMED)) as called:
            outcome = hub.claim("workbuddy")
        self.assertIs(outcome.status, ClaimStatus.ALREADY_CLAIMED)
        called.assert_not_called()  # 拿到锁后复检“本轮已领”命中：没有操作 GUI

    def test_ops_lock_skips_when_held(self):
        hub = make_hub(self.tmp.name, now="2026-12-22T10:05:00")
        lock_path = Path(self.tmp.name) / "schedule.lock"
        with OpsLock(lock_path) as outer:
            self.assertTrue(outer.held)
            self.assertEqual(hub.check_and_remind(), [])  # 另一个调度进程在处理：本次跳过
            self.assertEqual(hub.store.events(), [])
            self.assertEqual(hub.browser.opened, [])
        self.assertEqual(len(hub.check_and_remind()), 3)  # 释放后正常触发
        self.assertEqual(hub.check_and_remind(), [])  # 每轮只提醒一次


# ---- 时间预算 / 子进程超时 ----------------------------------------------------------
class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Backend:
    """离线后端：sleep 推进假时钟；OCR 可配置；记录点击。"""

    def __init__(self, clock: _Clock, text: str | None = None) -> None:
        self.clock = clock
        self.text = text
        self.window = screen.WindowInfo("1", "Fake", "fake", 0, 0, 1000, 700)
        self.clicks: list[tuple[float, float]] = []

    def missing_tools(self):
        return []

    def find_window(self, profile):
        return self.window

    def activate_maximize(self, window_id):
        return self.window

    def capture(self, path, win):
        return Path(path)

    def read_png(self, path):
        return screen.PngImage(4, 4, bytearray(bytes((255, 255, 255)) * 16))

    def ocr_text(self, image, region, langs):
        return self.text

    def click(self, win, rel_x, rel_y):
        self.clicks.append((rel_x, rel_y))
        return (0, 0)

    def key(self, key):
        pass

    def sleep(self, seconds):
        self.clock.now += seconds


PROFILE = {
    "calibrated": True,
    "window_classes": ["fake"],
    "after_activate_wait": 1.0,
    "verify_wait": 0,
    "steps": [{"action": "click", "x": 0.5, "y": 0.5, "wait": 1.0}],
    "button": {"region": [0.4, 0.4, 0.6, 0.6], "text": {"claimable": ["claim"], "claimed": ["claimed"]}},
}


class BudgetAndTimeoutTests(unittest.TestCase):
    def test_over_budget_stops_before_claim_click(self):
        clock = _Clock()
        backend = _Backend(clock, text="Claim")  # 一直识别为可领

        def slow_sleep(seconds: float) -> None:
            clock.now += 100.0  # 每次等待都“卡住”很久

        backend.sleep = slow_sleep
        outcome = automation.run_ui_claim(PROFILE, adapter_id="fake", adapter_name="Fake", backend=backend, budget_seconds=5.0, clock=clock)
        self.assertEqual(outcome.state, automation.STATE_ERROR)
        self.assertEqual(outcome.detail["reason_code"], "timeout")
        self.assertFalse(outcome.detail["clicked"])
        self.assertEqual(outcome.detail["actions"], [])  # 导航点击前就已停止
        self.assertNotIn("button_center", outcome.detail)

    def test_budget_zero_disables_and_claim_happens(self):
        clock = _Clock()
        backend = _Backend(clock, text="Claim")
        outcome = automation.run_ui_claim(PROFILE, adapter_id="fake", adapter_name="Fake", backend=backend, budget_seconds=0, clock=clock)
        self.assertEqual(outcome.state, automation.STATE_VERIFY_FAILED)  # 点了但验证仍是 Claim → 如实失败
        self.assertTrue(outcome.detail["clicked"])
        self.assertNotIn("reason_code", outcome.detail)
        self.assertNotIn("budget_seconds", outcome.detail)

    def test_profile_budget_override_and_default(self):
        clock = _Clock()
        outcome = automation.run_ui_claim({**PROFILE, "budget_seconds": 3.0}, adapter_id="fake", adapter_name="Fake", backend=_Backend(clock, text="Claim"), clock=clock)
        self.assertEqual(outcome.detail["budget_seconds"], 3.0)
        outcome = automation.run_ui_claim(PROFILE, adapter_id="fake", adapter_name="Fake", backend=_Backend(_Clock(), text="Claim"), clock=_Clock())
        self.assertEqual(outcome.detail["budget_seconds"], automation.DEFAULT_BUDGET_SECONDS)

    def test_hub_passes_budget_and_ui_profile_override_wins(self):
        seen = {}
        real = Hub._invoke_claim

        def spy(adapter, kwargs):
            seen.update(kwargs)
            return ClaimOutcome(ClaimStatus.ALREADY_CLAIMED, "已领", {})

        hub = make_hub(self._tmp.name, now=DAY1, claim={"budget_seconds": 77.0})
        with mock.patch.object(Hub, "_invoke_claim", staticmethod(spy)):
            hub.claim("workbuddy")
        self.assertEqual(seen["budget_seconds"], 77.0)
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        hub2 = make_hub(other.name, now=DAY1, claim={"budget_seconds": 77.0}, tools={"trae-cn": {"ui_profile": {"budget_seconds": 9.0}}})
        with mock.patch.object(Hub, "_invoke_claim", staticmethod(spy)):
            hub2.claim("trae-cn")
        self.assertEqual(seen["budget_seconds"], 9.0)
        self.assertIs(real, Hub.__dict__["_invoke_claim"].__func__)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def test_subprocess_timeout_is_recorded_and_classified(self):
        with mock.patch("app.screen.require_tools", return_value=[]), mock.patch("app.screen.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="xdotool", timeout=10)):
            backend = automation.X11Backend(display=":99")
            self.assertIsNone(backend.find_window({"window_classes": ["fake"], "window_titles": []}))
            self.assertEqual(backend.last_error(), "timeout")
            screen.clear_last_error()
            profile = {**PROFILE, "launch_wait": 0}
            outcome = automation.run_ui_claim(profile, adapter_id="fake", adapter_name="Fake", backend=backend, launch=lambda: None)
        self.assertEqual(outcome.state, automation.STATE_UNKNOWN)
        self.assertEqual(outcome.detail["reason_code"], "timeout")
        info = classify_outcome("unknown", outcome.detail, outcome.message)
        self.assertEqual((info.code, info.retryable), ("timeout", True))
        self.assertFalse(outcome.detail["clicked"])

    def test_normal_non_zero_exit_is_not_an_error(self):
        completed = subprocess.CompletedProcess(["xdotool", "search"], 1, "", "")  # xdotool search 无匹配时返回 1

        with mock.patch("app.screen.subprocess.run", return_value=completed):
            self.assertEqual(screen._run(["xdotool", "search", "--class", "nothing"]), completed)
        self.assertIsNone(screen.last_error())

    def test_spawn_failure_is_recorded(self):
        with mock.patch("app.screen.subprocess.run", side_effect=OSError("cannot execute")):
            self.assertIsNone(screen._run(["xdotool", "getdisplaygeometry"]))
        self.assertEqual(screen.last_error(), "spawn_failed")

    def test_timeout_env_override(self):
        with mock.patch.dict(os.environ, {"AICH_COMMAND_TIMEOUT": "2.5", "AICH_SCREENSHOT_TIMEOUT": "bad"}):
            self.assertEqual(screen._timeout("COMMAND", 10.0), 2.5)
            self.assertEqual(screen._timeout("SCREENSHOT", 15.0), 15.0)


# ---- 限流 / 部分成功 / 运行摘要 --------------------------------------------------------
class RateLimitAndPartialSuccessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.hub = make_hub(self.tmp.name, now=DAY1)

    def test_rate_limited_text_never_clicks_and_is_retryable(self):
        clock = _Clock()
        backend = _Backend(clock, text="Too many requests, please try later")
        outcome = automation.run_ui_claim(PROFILE, adapter_id="fake", adapter_name="Fake", backend=backend, clock=clock)
        self.assertEqual(outcome.state, automation.STATE_RATE_LIMITED)
        self.assertFalse(outcome.detail["clicked"])
        self.assertEqual(backend.clicks, [(0.5, 0.5)])  # 只有导航点击，没有领取点击
        self.assertEqual(automation.classify_text("Too many requests"), automation.STATE_RATE_LIMITED)
        self.assertEqual(automation.classify_text("请求过于频繁"), automation.STATE_RATE_LIMITED)

    def test_rate_limited_priority_below_unavailable_and_above_claim(self):
        self.assertEqual(automation.classify_text("Claim 100 credits daily"), automation.STATE_CLAIMABLE)
        self.assertEqual(automation.classify_text("Rate limit exceeded. Claim"), automation.STATE_RATE_LIMITED)
        self.assertEqual(automation.classify_text("This offer has ended. Rate limit"), automation.STATE_UNAVAILABLE)
        self.assertEqual(automation.classify_text("Claimed today. Too many requests"), automation.STATE_CLAIMED)

    def test_hub_records_rate_limited_attention_with_code(self):
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_RATE_LIMITED, "识别为请求过于频繁")):
            outcome = self.hub.claim("qoder-cn")
        self.assertIs(outcome.status, ClaimStatus.UNKNOWN)
        self.assertEqual(outcome.detail["error"]["code"], "rate_limited")
        attention = self.hub.status("qoder-cn")["attention"]
        self.assertEqual(attention["reason"], "rate_limited")
        self.assertEqual(attention["code"], "rate_limited")
        self.assertTrue(attention["retryable"])
        event = self.hub.store.events()[0]
        self.assertEqual(event["detail"], {"reason": "rate_limited", "code": "rate_limited", "category": "terminal", "retryable": True})

    def test_partial_success_records_only_real_claims_and_attention_codes(self):
        def fake_run(profile, **kwargs):
            tool = kwargs["adapter_id"]
            if tool == "workbuddy":
                return ui(automation.STATE_SUCCESS, "已点击领取并验证按钮变为已领取", clicked=True, verified=True)
            if tool == "qoder-cn":
                return ui(automation.STATE_NEED_LOGIN, "登录已失效", method="ocr")
            if tool == "trae-cn":
                return ui(automation.STATE_UNKNOWN, "布局不符", method="layout_guard")
            return ui(automation.STATE_UNKNOWN, "x")  # zcode：周二不在时段，实际不会走到这里

        with mock.patch(RUN_UI, side_effect=fake_run):
            outcomes = self.hub.run_claims(["workbuddy", "qoder-cn", "trae-cn"])
        self.assertEqual([o.status for o in outcomes], [ClaimStatus.SUCCESS, ClaimStatus.NEED_LOGIN, ClaimStatus.UNKNOWN])
        self.assertEqual([c["source"] for c in self.hub.store.claims("workbuddy")], ["auto"])
        self.assertEqual(self.hub.store.claims("qoder-cn"), [])
        self.assertEqual(self.hub.store.claims("trae-cn"), [])
        self.assertEqual(self.hub.status("qoder-cn")["attention"]["code"], "need_login")
        self.assertEqual(self.hub.status("trae-cn")["attention"]["code"], "layout_guard")
        run = self.hub.store.last_run()
        self.assertEqual(run["tools"], ["workbuddy", "qoder-cn", "trae-cn"])
        self.assertEqual(run["results"], {"workbuddy": {"status": "success", "code": ""}, "qoder-cn": {"status": "need_login", "code": "need_login"}, "trae-cn": {"status": "unknown", "code": "layout_guard"}})

    def test_exception_in_one_tool_is_isolated_and_classified(self):
        def boom(adapter, kwargs):
            if adapter.id == "qoder-cn":
                raise RuntimeError("kaboom")
            return ClaimOutcome(ClaimStatus.ALREADY_CLAIMED, "已领", {})

        with mock.patch.object(Hub, "_invoke_claim", staticmethod(boom)):
            outcomes = self.hub.run_claims(["qoder-cn", "workbuddy"])
        self.assertEqual([o.status for o in outcomes], [ClaimStatus.ERROR, ClaimStatus.ALREADY_CLAIMED])
        self.assertEqual(outcomes[0].detail["error"]["code"], "adapter_error")
        self.assertFalse(outcomes[0].detail["error"]["retryable"])
        self.assertEqual(self.hub.status("qoder-cn")["attention"]["reason"], "error")

    def test_dry_run_and_all_not_open_write_nothing(self):
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_CLAIMED)):
            self.hub.run_claims(["workbuddy"], dry_run=True)
        self.assertEqual(self.hub.store.runs(), [])
        self.assertFalse(Path(self.tmp.name, "credits.json").exists())
        freeze_clock(self, "2026-12-22T09:00:00")  # 周二：Weekend Build 不在时段，不启动 GUI
        self.assertEqual(self.hub.run_claims(["zcode"])[0].status, ClaimStatus.NOT_OPEN)
        self.assertEqual(self.hub.store.runs(), [])  # 全部“未开放”= 没有发生任何尝试
        self.assertFalse(Path(self.tmp.name, "credits.json").exists())

    def test_runs_are_bounded_and_survive_reload(self):
        for index in range(MAX_RUNS + 5):
            self.hub.store.add_run({"at": f"2026-12-{index % 28 + 1:02d}T10:00:{index % 60:02d}", "tools": ["workbuddy"], "results": {"workbuddy": {"status": "success", "code": ""}}})
        self.assertEqual(len(self.hub.store.runs(100000)), MAX_RUNS)
        reloaded = Store(self.hub.store.path)
        self.assertEqual(len(reloaded.runs(100000)), MAX_RUNS)


# ---- 状态损坏与恢复 ------------------------------------------------------------------
class CorruptionRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "data" / "credits.json"
        self.backup = self.path.with_name("credits.json.bak")

    def test_backup_holds_previous_good_state_and_restores_after_corruption(self):
        store = Store(self.path)
        store.add_claim("workbuddy", "2026-12-26T10:00:00", "auto")
        store.add_claim("qoder-cn", "2026-12-27T10:00:00", "auto")  # 这次写入前把上一份好状态留作 .bak
        self.assertTrue(self.backup.exists())
        self.assertEqual([c["claimed_at"] for c in json.loads(self.backup.read_text(encoding="utf-8"))["tools"]["workbuddy"]["claims"]], ["2026-12-26T10:00:00"])
        self.path.write_text("{ this is not json", encoding="utf-8")  # 主文件损坏（掉电 / 半截写入）
        recovered = Store(self.path)
        self.assertTrue(recovered.recovered_from_backup)
        self.assertEqual(recovered.claims("workbuddy"), [{"claimed_at": "2026-12-26T10:00:00", "source": "auto"}])
        self.assertEqual(recovered.claims("qoder-cn"), [])  # 备份是上一份好状态：最后一次写入丢失，如实呈现
        self.assertEqual(len(list(self.path.parent.glob("credits.json.corrupt-*"))), 1)  # 损坏文件保留排查
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["tools"]["workbuddy"]["claims"][0]["claimed_at"], "2026-12-26T10:00:00")
        self.assertNotIn("not json", self.backup.read_text(encoding="utf-8"))  # 备份没有被损坏内容覆盖
        recovered.add_claim("trae-cn", "2026-12-27T10:00:00", "auto")  # 恢复后可继续正常写入

    def test_both_corrupt_falls_back_to_empty_and_quarantines(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("[1, 2, 3]", encoding="utf-8")
        self.backup.write_text("{ also broken", encoding="utf-8")
        store = Store(self.path)
        self.assertFalse(store.recovered_from_backup)
        self.assertEqual(store.claims("workbuddy"), [])
        self.assertEqual(len(list(self.path.parent.glob("credits.json.corrupt-*"))), 1)

    def test_deleted_file_is_not_resurrected_from_backup(self):
        store = Store(self.path)
        store.add_claim("workbuddy", "2026-12-26T10:00:00", "auto")
        self.path.unlink()  # 用户主动删除数据文件 = 清空
        self.assertEqual(Store(self.path).claims("workbuddy"), [])

    def test_runtime_corruption_keeps_memory_then_heals_on_next_save(self):
        store = Store(self.path)
        store.add_claim("workbuddy", "2026-12-26T10:00:00", "auto")
        self.path.write_text("{ half-written", encoding="utf-8")
        self.assertEqual(len(store.claims("workbuddy")), 1)
        store.add_claim("qoder-cn", "2026-12-27T10:00:00", "auto")
        self.assertEqual(len(Store(self.path).claims("workbuddy")), 1)  # 主文件恢复为完整内容
        self.assertEqual(len(Store(self.path).claims("qoder-cn")), 1)

    def test_leftover_tmp_file_is_ignored_and_replaced(self):
        self.path.parent.mkdir(parents=True)
        store = Store(self.path)
        tmp = self.path.with_name("credits.json.tmp")
        tmp.write_text("garbage", encoding="utf-8")
        store.add_claim("workbuddy", "2026-12-26T10:00:00", "auto")
        self.assertFalse(tmp.exists())  # 临时文件被原子替换，残留的垃圾不会被读入
        self.assertEqual(len(Store(self.path).claims("workbuddy")), 1)

    def test_old_files_without_runs_and_detail_still_load(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({"version": 1, "tools": {"workbuddy": {"claims": [{"claimed_at": "2026-12-26T10:00:00"}]}}, "events": [{"at": "2026-12-26T10:00:00", "code": "x", "message": "m", "tool": "workbuddy"}]}), encoding="utf-8")
        store = Store(self.path)
        self.assertEqual(store.runs(), [])
        self.assertNotIn("detail", store.events()[0])
        self.assertEqual(store.claims("workbuddy"), [{"claimed_at": "2026-12-26T10:00:00", "source": "manual"}])


# ---- 脱敏 ----------------------------------------------------------------------------
class RedactionTests(unittest.TestCase):
    def test_patterns(self):
        self.assertEqual(redact("联系 someone.example@gmail.com"), "联系 [邮箱]")
        self.assertEqual(redact("手机 13812345678"), "手机 [手机号]")
        self.assertEqual(redact("卡号 6222021234567890123"), "卡号 [长数字]")
        self.assertIn("[已脱敏]", redact("token=abc1234567890xyz"))
        self.assertIn("[已脱敏]", redact('{"refresh_token": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop"}'))
        self.assertEqual(redact("Authorization: Bearer abcdef1234567890"), "Authorization: Bearer [已脱敏]")
        self.assertEqual(redact("Authorization: Basic dXNlcjpwYXNzd29yZA=="), "Authorization: Basic [已脱敏]")
        self.assertEqual(redact("时间 1798419600 / 2026-12-27 12:40:16 / +100"), "时间 1798419600 / 2026-12-27 12:40:16 / +100")  # 正常数字不受影响

    def test_home_paths(self):
        home = str(Path.home())
        self.assertEqual(redact(f"{home}/projects/x/data/credits.json"), "~/projects/x/data/credits.json")
        self.assertEqual(redact("/home/alice/secret.txt"), "~/secret.txt")
        self.assertEqual(redact("(/Users/bob/a.json)"), "(~/a.json)")

    def test_redact_obj_is_recursive_and_non_mutating(self):
        original = {"ocr_excerpt": "user x@y.zz", "nested": [{"path": "/home/carol/data.png"}], "n": 5}
        out = redact_obj(original)
        self.assertEqual(out["ocr_excerpt"], "user [邮箱]")
        self.assertEqual(out["nested"][0]["path"], "~/data.png")
        self.assertEqual(out["n"], 5)
        self.assertEqual(original["ocr_excerpt"], "user x@y.zz")

    def test_looks_secret(self):
        self.assertTrue(looks_secret("sk-abcdefghijklmnopqrstuv"))
        self.assertTrue(looks_secret("password=hunter2hunter2"))
        self.assertFalse(looks_secret("/opt/app/bin"))
        self.assertFalse(looks_secret("short"))

    def test_log_lines_are_redacted_in_file_and_console(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        log_path = Path(tmp.name) / "app.log"
        err = io.StringIO()
        try:
            with redirect_stderr(err):  # 先接管 stderr，再建 handler（handler 在创建时绑定流）
                logger = setup_logging(log_path, console_level=logging.INFO)
                logger.setLevel(logging.INFO)
                logger.warning("登录账号 someone@example.com 的 token=abc1234567890xyz 已失效")
                logger.info("数据文件 %s", str(Path.home() / "data" / "credits.json"))
            for handler in logger.handlers:
                handler.flush()
            text = log_path.read_text(encoding="utf-8")
        finally:
            logger = setup_logging(None, console_level=None)
            logger.setLevel(logging.CRITICAL)
        for rendered in (text, err.getvalue()):
            self.assertNotIn("someone@example.com", rendered)
            self.assertNotIn("abc1234567890xyz", rendered)
            self.assertNotIn(str(Path.home()), rendered)
            self.assertIn("[邮箱]", rendered)
            self.assertIn("~/data/credits.json", rendered)

    def test_cli_json_output_is_redacted(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {"AICH_CONFIG": str(Path(tmp.name) / "config.json"), "AICH_DATA_FILE": str(Path(tmp.name) / "credits.json"), "AICH_LOG_FILE": str(Path(tmp.name) / "app.log")}
        freeze_clock(self, "2026-12-22T09:00:00")
        outcome = automation.UiOutcome(automation.STATE_NEED_LOGIN, "登录已失效", {"ocr_excerpt": "account foo@bar.com token=abcdefgh12345", "screenshots": []})
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch("webbrowser.open", return_value=True), mock.patch(RUN_UI, return_value=outcome):
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                code = main(["claim", "qoder-cn", "--dry-run", "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(out.getvalue())
        excerpt = payload["results"][0]["detail"]["ocr_excerpt"]
        self.assertNotIn("foo@bar.com", excerpt)
        self.assertNotIn("abcdefgh12345", excerpt)
        self.assertIn("[邮箱]", excerpt)


# ---- 通知投递 ------------------------------------------------------------------------
class NotifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_build_argv_redacts_placeholders_and_parses_strings(self):
        argv = build_argv("notify-send {name} {message}", {"{name}": "Qoder", "{message}": "token=abcdefghijklmnop 请处理"})
        self.assertEqual(argv[:2], ["notify-send", "Qoder"])
        self.assertIn("[已脱敏]", argv[2])
        with self.assertRaises(NotifyConfigError):
            build_argv("notify-send 'unterminated", {})

    def test_retry_on_nonzero_exit_then_success(self):
        runs, sleeps = [], []

        def runner(argv, **kwargs):
            runs.append(argv)
            return subprocess.CompletedProcess(argv, 1 if len(runs) < 3 else 0, "", "")

        result = run_notify(["notify-send", "x"], runner=runner, sleep=sleeps.append, policy=RetryPolicy(attempts=4, base_delay=0.2, jitter=0.0))
        self.assertTrue(result.ok)
        self.assertEqual((result.attempts, len(runs), sleeps), (3, 3, [0.2, 0.4]))

    def test_gives_up_after_policy_attempts(self):
        runner = lambda argv, **kwargs: subprocess.CompletedProcess(argv, 2, "", "")  # noqa: E731
        sleeps = []
        result = run_notify(["x"], runner=runner, sleep=sleeps.append, policy=RetryPolicy(attempts=3, jitter=0.0))
        self.assertFalse(result.ok)
        self.assertEqual((result.attempts, result.returncode, len(sleeps)), (3, 2, 2))

    def test_missing_binary_is_not_retried(self):
        runs = []

        def runner(argv, **kwargs):
            runs.append(argv)
            raise FileNotFoundError("no such binary")

        sleeps = []
        result = run_notify(["definitely-missing"], runner=runner, sleep=sleeps.append, policy=RetryPolicy(attempts=5))
        self.assertFalse(result.ok)
        self.assertTrue(result.not_found)
        self.assertEqual((result.attempts, sleeps), (1, []))

    def test_timeout_is_retried_and_reported(self):
        runner = lambda argv, **kwargs: (_ for _ in ()).throw(subprocess.TimeoutExpired(argv, 10))  # noqa: E731
        result = run_notify(["x"], runner=runner, sleep=lambda s: None, policy=RetryPolicy(attempts=2))
        self.assertFalse(result.ok)
        self.assertEqual(result.attempts, 2)
        self.assertIn("超时", result.error)

    def test_payload_is_redacted_json_on_stdin(self):
        seen = {}

        def runner(argv, **kwargs):
            seen.update(kwargs)
            return subprocess.CompletedProcess(argv, 0, "", "")

        payload = {"tool_id": "qoder-cn", "message": "account x@y.zz cookie: abcdef123456", "detail": {"path": "/home/alice/data/screenshots/a.png"}}
        self.assertTrue(run_notify(["hook"], payload=payload, runner=runner, policy=RetryPolicy(attempts=1)).ok)
        sent = json.loads(seen["input"])
        self.assertNotIn("x@y.zz", seen["input"])
        self.assertNotIn("abcdef123456", seen["input"])
        self.assertEqual(sent["detail"]["path"], "~/data/screenshots/a.png")

    def test_reminder_event_id_is_stable_for_dedup(self):
        from app.hub import Reminder

        reminder = Reminder("qoder-cn", "Qoder 国内版", "claim", "msg", "2026-12-22T10:05:00", "2026-12-22T10:00:00")
        first = build_argv(["hook", "{event_id}"], {"{event_id}": f"{reminder.kind}:{reminder.tool_id}:{reminder.marker}"})
        second = build_argv(["hook", "{event_id}"], {"{event_id}": f"{reminder.kind}:{reminder.tool_id}:{reminder.marker}"})
        self.assertEqual(first, second)
        self.assertEqual(first[1], "claim:qoder-cn:2026-12-22T10:00:00")

    def test_hub_notify_failure_is_tolerated_and_retried(self):
        hub = make_hub(self.tmp.name, now="2026-12-22T10:05:00", schedule={"notify_command": ["definitely-missing-binary-xyz"], "open_dashboard": False})
        sleeps = []
        hub._notify_sleep = sleeps.append
        with mock.patch("app.notify.subprocess.run", side_effect=FileNotFoundError("x")):
            self.assertEqual(len(hub.check_and_remind()), 3)  # 通知失败不影响提醒本身
        self.assertEqual(sleeps, [])  # 可执行文件不存在：不重试

    def test_hub_notify_retry_policy_from_config(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        hub = make_hub(other.name, now="2026-12-22T10:05:00", schedule={"notify_command": ["hook"], "open_dashboard": False, "notify_retry": {"attempts": 3, "jitter": 0.0}})
        calls = []
        runner = lambda argv, **kwargs: (calls.append(argv), subprocess.CompletedProcess(argv, 1, "", ""))[1]  # noqa: E731
        hub._notify_sleep = lambda s: None
        with mock.patch("app.notify.subprocess.run", side_effect=runner):
            hub.check_and_remind()
        self.assertEqual(len(calls), 9)  # 3 条提醒 × 3 次尝试


if __name__ == "__main__":
    unittest.main()
