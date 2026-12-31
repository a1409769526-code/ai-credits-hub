"""自动领取循环加固（2026-12-26）：点击台账防重复领取、claim 进程锁、单工具异常不中断 --all、--retry-click。

全部离线：不启动 GUI、不调用 xdotool/scrot（UI 自动化入口被 patch 成返回固定结果）。
背景：2026-12-25 WorkBuddy 自动点击实际领到但验证失败（verify_failed）。旧逻辑下再次运行 claim 会
再点一次；现在同一领取周期内点击过且未得到 success/already_claimed 时，再次 claim 只识别不点击。
"""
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
    from .helpers import discover, fixed_clock, freeze_clock, make_hub
except ImportError:  # pragma: no cover
    from helpers import discover, fixed_clock, freeze_clock, make_hub

discover()

from app import automation  # noqa: E402
from app.adapters import ClaimOutcome, ClaimStatus  # noqa: E402
from app.cli import main  # noqa: E402
from app.hub import ClaimLock, ClaimLockError, Hub  # noqa: E402
from app.store import MAX_CLICKS, Store  # noqa: E402

DAY1 = "2026-12-22T09:00:00"
DAY2 = "2026-12-23T09:00:00"
PERIOD_DAY1 = "2026-12-22T00:00:00"
RUN_UI = "app.adapters._ui.run_ui_claim"


def ui(state: str, message: str = "结果", **detail) -> automation.UiOutcome:
    detail.setdefault("clicked", False)
    return automation.UiOutcome(state, message, detail)


class ClickLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.hub = make_hub(self.tmp.name, now=DAY1)

    def test_real_click_is_recorded_in_ledger(self):
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_VERIFY_FAILED, clicked=True)) as called:
            outcome = self.hub.claim("workbuddy")
        self.assertIs(outcome.status, ClaimStatus.ERROR)
        self.assertTrue(called.call_args.kwargs["dry_run"] is False)
        self.assertEqual(self.hub.store.clicks_since("workbuddy", PERIOD_DAY1), [{"at": DAY1, "period_start": PERIOD_DAY1, "result": "error"}])
        self.assertEqual(self.hub.store.claims("workbuddy"), [])  # 验证失败不记领取

    def test_second_run_same_period_only_recognizes_never_clicks(self):
        # 第一次：点击一次但验证失败；第二次：界面仍显示可领 → 只识别不点击，标记需处理
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_VERIFY_FAILED, clicked=True)):
            self.hub.claim("workbuddy")
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_WOULD_CLAIM, "识别为可领取", clicked=False)) as called:
            outcome = self.hub.claim("workbuddy")
        self.assertTrue(called.call_args.kwargs["dry_run"] is True)  # 适配器以只识别模式运行
        self.assertIs(outcome.status, ClaimStatus.UNKNOWN)
        self.assertTrue(outcome.detail["repeat_click_blocked"])
        self.assertTrue(outcome.detail["recognition_only"])
        self.assertFalse(outcome.detail["clicked"])
        self.assertEqual(len(outcome.detail["prior_clicks"]), 1)
        self.assertIn("--retry-click", outcome.message)
        attention = self.hub.status("workbuddy")["attention"]
        self.assertEqual(attention["reason"], "repeat_click_blocked")
        self.assertEqual(self.hub.store.claims("workbuddy"), [])
        self.assertEqual(len(self.hub.store.clicks_since("workbuddy", PERIOD_DAY1)), 1)  # 没有新增点击

    def test_retry_click_flag_allows_exactly_one_more_click(self):
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_VERIFY_FAILED, clicked=True)):
            self.hub.claim("workbuddy")
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_SUCCESS, "已领取", clicked=True)) as called:
            outcome = self.hub.claim("workbuddy", allow_repeat_click=True)
        self.assertIs(outcome.status, ClaimStatus.SUCCESS)
        self.assertTrue(called.call_args.kwargs["dry_run"] is False)
        self.assertEqual(self.hub.store.claims("workbuddy")[0]["source"], "auto")
        self.assertEqual(len(self.hub.store.clicks_since("workbuddy", PERIOD_DAY1)), 2)
        self.assertIsNone(self.hub.status("workbuddy")["attention"])
        # 领取已记录：之后的 claim 直接短路，不再操作 GUI
        with mock.patch(RUN_UI, side_effect=AssertionError("已领后不得再触发 UI")):
            again = self.hub.claim("workbuddy")
        self.assertIs(again.status, ClaimStatus.ALREADY_CLAIMED)

    def test_recognition_only_run_that_sees_claimed_records_the_claim(self):
        # 点击后验证失败，再跑一次只识别：这次识别为已领 → 记录领取（auto）、清除需处理
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_VERIFY_FAILED, clicked=True)):
            self.hub.claim("workbuddy")
        self.assertIsNotNone(self.hub.status("workbuddy")["attention"])
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_CLAIMED, "今日已领取")) as called:
            outcome = self.hub.claim("workbuddy")
        self.assertTrue(called.call_args.kwargs["dry_run"] is True)  # 仍然只识别
        self.assertIs(outcome.status, ClaimStatus.ALREADY_CLAIMED)
        self.assertEqual(self.hub.store.claims("workbuddy")[0]["source"], "auto")
        self.assertIsNone(self.hub.status("workbuddy")["attention"])
        self.assertEqual(self.hub.store.events()[0]["code"], "auto_already_claimed")

    def test_undo_clears_ledger_so_next_run_clicks_again(self):
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_VERIFY_FAILED, clicked=True)):
            self.hub.claim("workbuddy")
        self.assertEqual(len(self.hub.store.clicks_since("workbuddy", PERIOD_DAY1)), 1)
        self.assertEqual(self.hub.unclaim("workbuddy"), 0)  # 没有领取记录可撤销……
        self.assertEqual(self.hub.store.clicks_since("workbuddy", PERIOD_DAY1), [])  # ……但点击台账已清空
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_WOULD_CLAIM)) as called:
            self.hub.claim("workbuddy")
        self.assertTrue(called.call_args.kwargs["dry_run"] is False)

    def test_click_in_previous_period_does_not_block_new_period(self):
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_VERIFY_FAILED, clicked=True)):
            make_hub(self.tmp.name, now=DAY1).claim("workbuddy")
        next_day = make_hub(self.tmp.name, now=DAY2)
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_WOULD_CLAIM)) as called:
            outcome = next_day.claim("workbuddy")
        self.assertTrue(called.call_args.kwargs["dry_run"] is False)
        self.assertIs(outcome.status, ClaimStatus.WOULD_CLAIM)

    def test_dry_run_never_touches_ledger_or_lock(self):
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_WOULD_CLAIM)) as called:
            outcome = self.hub.claim("workbuddy", dry_run=True)
        self.assertIs(outcome.status, ClaimStatus.WOULD_CLAIM)
        self.assertTrue(called.call_args.kwargs["dry_run"] is True)
        self.assertEqual(self.hub.store.clicks_since("workbuddy", PERIOD_DAY1), [])
        self.assertFalse((Path(self.tmp.name) / "claim.lock").exists())
        self.assertFalse((Path(self.tmp.name) / "credits.json").exists())  # dry-run 不写 store

    def test_unrecognized_states_without_click_do_not_create_ledger_entries(self):
        for state in (automation.STATE_UNKNOWN, automation.STATE_NEED_LOGIN, automation.STATE_NEED_CAPTCHA):
            with self.subTest(state=state), mock.patch(RUN_UI, return_value=ui(state, clicked=False)):
                self.hub.claim("trae-cn")
                # 不点击的结果不进台账：下次仍可正常尝试
                self.assertEqual(self.hub.store.clicks_since("trae-cn", PERIOD_DAY1), [])

    def test_sold_out_and_not_open_are_reported_distinctly(self):
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_SOLD_OUT, "名额已用完")):
            outcome = self.hub.claim("qoder-cn")
        self.assertIs(outcome.status, ClaimStatus.UNKNOWN)
        self.assertEqual(self.hub.status("qoder-cn")["attention"]["reason"], "sold_out")
        fake = mock.patch("app.adapters._ui.run_ui_claim", return_value=ui(automation.STATE_UNKNOWN))
        with fake, mock.patch("app.adapters._ui._STATUS_MAP", {automation.STATE_UNKNOWN: ClaimStatus.NOT_OPEN}):
            outcome = self.hub.claim("workbuddy")
        self.assertIs(outcome.status, ClaimStatus.NOT_OPEN)
        self.assertIsNone(self.hub.status("workbuddy")["attention"])  # 未开放不算需处理
        self.assertEqual(self.hub.store.claims("workbuddy"), [])


class StoreLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "credits.json"
        self.store = Store(self.path)

    def test_add_and_query(self):
        self.store.add_click("workbuddy", "2026-12-22T09:00:00", PERIOD_DAY1, "error")
        # 同一秒内的两次点击是两次独立记录（不得按时间合并，否则会少算一次真实点击）
        self.store.add_click("workbuddy", "2026-12-22T09:00:00", PERIOD_DAY1, "error")
        self.store.add_click("workbuddy", "2026-12-22T10:00:00", PERIOD_DAY1, "success")
        self.store.add_click("workbuddy", "2026-12-23T09:00:00", "2026-12-23T00:00:00", "success")
        self.assertEqual([c["at"] for c in self.store.clicks_since("workbuddy", PERIOD_DAY1)], ["2026-12-22T09:00:00", "2026-12-22T09:00:00", "2026-12-22T10:00:00", "2026-12-23T09:00:00"])
        since = self.store.clicks_since("workbuddy", "2026-12-22T09:30:00")
        self.assertEqual([(c["at"], c["result"]) for c in since], [("2026-12-22T10:00:00", "success"), ("2026-12-23T09:00:00", "success")])
        self.assertEqual(self.store.clicks_since("qoder-cn", PERIOD_DAY1), [])

    def test_remove_clicks_since(self):
        self.store.add_click("workbuddy", "2026-12-22T09:00:00", PERIOD_DAY1, "error")
        self.store.add_click("workbuddy", "2026-12-23T09:00:00", "2026-12-23T00:00:00", "error")
        self.assertEqual(self.store.remove_clicks_since("workbuddy", "2026-12-23T00:00:00"), 1)
        self.assertEqual([c["at"] for c in self.store.clicks_since("workbuddy", PERIOD_DAY1)], ["2026-12-22T09:00:00"])
        self.assertEqual(self.store.remove_clicks_since("workbuddy", PERIOD_DAY1), 1)
        self.assertEqual(self.store.remove_clicks_since("workbuddy", PERIOD_DAY1), 0)

    def test_clicks_persist_and_old_files_without_clicks_still_load(self):
        self.store.add_click("workbuddy", "2026-12-22T09:00:00", PERIOD_DAY1, "verify_failed")
        reloaded = Store(self.path)
        self.assertEqual(reloaded.tool_data("workbuddy")["clicks"], [{"at": "2026-12-22T09:00:00", "period_start": PERIOD_DAY1, "result": "verify_failed"}])
        legacy = Path(self.tmp.name) / "legacy.json"
        legacy.write_text(json.dumps({"version": 1, "tools": {"qoder-cn": {"claims": [{"claimed_at": "2026-12-22T10:06:00", "source": "web"}]}}}), encoding="utf-8")
        self.assertEqual(Store(legacy).tool_data("qoder-cn")["clicks"], [])
        # 脏数据被清洗
        legacy.write_text(json.dumps({"version": 1, "tools": {"qoder-cn": {"clicks": [{"at": 5}, {"at": "2026-12-22T10:00:00", "result": "success"}, "junk"]}}}), encoding="utf-8")
        self.assertEqual(Store(legacy).tool_data("qoder-cn")["clicks"], [{"at": "2026-12-22T10:00:00", "period_start": "", "result": "success"}])

    def test_ledger_is_bounded(self):
        for index in range(MAX_CLICKS + 10):
            self.store.add_click("workbuddy", f"2026-12-22T{index // 60:02d}:{index % 60:02d}:00", PERIOD_DAY1, "error")
        self.assertEqual(len(self.store.clicks_since("workbuddy", PERIOD_DAY1)), MAX_CLICKS)


class ClaimLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.hub = make_hub(self.tmp.name, now=DAY1)

    def test_lock_rejects_second_holder_and_releases(self):
        if not sys.platform.startswith("linux"):
            self.skipTest("fcntl.flock 语义仅在 Linux 上验证")
        import fcntl

        lock_path = Path(self.tmp.name) / "claim.lock"
        holder = ClaimLock(lock_path)
        with holder:
            with mock.patch(RUN_UI) as called:
                outcome = self.hub.claim("workbuddy")
            self.assertIs(outcome.status, ClaimStatus.ERROR)
            self.assertTrue(outcome.detail["lock_skipped"])
            self.assertIn("另一个 claim 进程", outcome.message)
            called.assert_not_called()  # 拿不到锁：绝不操作 GUI
            self.assertEqual(self.hub.store.clicks_since("workbuddy", PERIOD_DAY1), [])
            self.assertIsNone(self.hub.status("workbuddy")["attention"])
            # dry-run 不需要锁，照常运行
            with mock.patch(RUN_UI, return_value=ui(automation.STATE_CLAIMED)) as called:
                self.hub.claim("workbuddy", dry_run=True)
            self.assertEqual(called.call_count, 1)
        # 释放后可再次获取并正常运行
        with mock.patch(RUN_UI, return_value=ui(automation.STATE_CLAIMED)):
            self.assertIs(self.hub.claim("workbuddy").status, ClaimStatus.ALREADY_CLAIMED)

    def test_lock_error_when_unavailable_is_contained(self):
        with mock.patch("app.hub.ClaimLock.__enter__", side_effect=ClaimLockError("锁不可用")):
            outcome = self.hub.claim("workbuddy")
        self.assertIs(outcome.status, ClaimStatus.ERROR)
        self.assertTrue(outcome.detail["lock_skipped"])

    def test_adapter_runs_while_lock_held_and_lock_released_after(self):
        if not sys.platform.startswith("linux"):
            self.skipTest("fcntl.flock 语义仅在 Linux 上验证")
        import fcntl

        lock_path = Path(self.tmp.name) / "claim.lock"
        seen = {}

        def probe(profile, **kwargs):
            # 适配器运行期间，另开一个文件描述符尝试加锁：必须失败（说明 claim 正持有锁）
            fh = open(lock_path, "a+")
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                seen["held"] = False
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except BlockingIOError:
                seen["held"] = True
            finally:
                fh.close()
            return ui(automation.STATE_CLAIMED)

        with mock.patch(RUN_UI, side_effect=probe):
            self.assertIs(self.hub.claim("workbuddy").status, ClaimStatus.ALREADY_CLAIMED)
        self.assertTrue(seen["held"])
        with ClaimLock(lock_path):  # 运行结束后锁已释放
            pass
        with ClaimLock(lock_path):
            pass


class ClaimAllLoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = {"AICH_CONFIG": str(self.root / "config.json"), "AICH_DATA_FILE": str(self.root / "data" / "credits.json"), "AICH_LOG_FILE": str(self.root / "app.log")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        freeze_clock(self, DAY1)  # 周二：zcode 不在 Weekend Build 时段 → not_open

    def _run(self, *args):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = main(list(args))
        return code, out.getvalue()

    def test_one_tool_exception_does_not_abort_other_tools(self):
        real_claim = Hub.claim

        def flaky(self, tool_id, **kwargs):
            if tool_id == "qoder-cn":
                raise RuntimeError("boom in status")
            return real_claim(self, tool_id, **kwargs)

        with mock.patch.object(Hub, "claim", flaky), mock.patch(RUN_UI, return_value=ui(automation.STATE_CLAIMED, "今日已领取")) as called:
            code, out = self._run("claim", "--all", "--dry-run", "--json")
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual([r["tool_id"] for r in payload["results"]], ["workbuddy", "qoder-cn", "trae-cn", "zcode"])
        statuses = {r["tool_id"]: r["status"] for r in payload["results"]}
        self.assertEqual(statuses, {"workbuddy": "already_claimed", "qoder-cn": "error", "trae-cn": "already_claimed", "zcode": "not_open"})
        self.assertIn("boom in status", next(r for r in payload["results"] if r["tool_id"] == "qoder-cn")["message"])
        self.assertEqual([c.kwargs["adapter_id"] for c in called.call_args_list], ["workbuddy", "trae-cn"])  # 其余两台照常处理

    def test_retry_click_flag_is_passed_through(self):
        outcome = ClaimOutcome(ClaimStatus.WOULD_CLAIM, "ok")
        with mock.patch.object(Hub, "claim", return_value=outcome) as claimed:
            code, _ = self._run("claim", "workbuddy")
        self.assertEqual(code, 0)
        self.assertFalse(claimed.call_args.kwargs["allow_repeat_click"])
        with mock.patch.object(Hub, "claim", return_value=outcome) as claimed:
            code, _ = self._run("claim", "--all", "--retry-click")
        self.assertEqual(code, 0)
        self.assertTrue(all(c.kwargs["allow_repeat_click"] for c in claimed.call_args_list))

    def test_repeat_click_blocked_is_explained_in_text_output(self):
        blocked = ClaimOutcome(ClaimStatus.UNKNOWN, "本轮已自动点击过 1 次且未验证成功", {"repeat_click_blocked": True})
        with mock.patch.object(Hub, "claim", return_value=blocked):
            code, out = self._run("claim", "workbuddy")
        self.assertEqual(code, 1)
        self.assertIn("[unknown]", out)
        self.assertIn("--retry-click", out)

    def test_not_open_is_not_an_error(self):
        closed = ClaimOutcome(ClaimStatus.NOT_OPEN, "当前不在可领取时段")
        with mock.patch.object(Hub, "claim", return_value=closed):
            code, out = self._run("claim", "zcode", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["results"][0]["status"], "not_open")


if __name__ == "__main__":
    unittest.main()
