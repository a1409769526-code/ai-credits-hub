"""调度计划（app/planning.py）：下次运行、跨天 / 跨月 / 跨年、补跑判定、宽限期、冲突、抖动、CLI 预览。"""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

try:
    from .helpers import discover, freeze_clock, make_hub
except ImportError:  # pragma: no cover
    from helpers import discover, freeze_clock, make_hub

discover()

from app.adapters.base import ClaimOutcome, ClaimStatus  # noqa: E402
from app.adapters.zcode import ZcodeAdapter  # noqa: E402
from app.cli import main  # noqa: E402
from app.core import parse_iso  # noqa: E402
from app.hub import ClaimLock, Hub  # noqa: E402
from app.planning import build_plan, format_plan  # noqa: E402


def item(plan: dict, tool_id: str) -> dict:
    return next(i for i in plan["items"] if i["tool_id"] == tool_id)


def ran(hub: Hub, at: str, tool_id: str = "trae-cn", status: str = "error", code: str = "not_calibrated") -> None:
    hub.store.add_run({"at": at, "tools": [tool_id], "results": {tool_id: {"status": status, "code": code}}})


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def plan(self, now: str = "2026-12-22T09:00:00", sub: str = "a", **overrides) -> tuple[Hub, dict]:
        """每个用例独立的子目录，避免上一用例的记录影响下一用例。"""
        Path(self.tmp.name, sub).mkdir(parents=True, exist_ok=True)
        hub = make_hub(str(Path(self.tmp.name, sub)), now=now, **overrides)
        return hub, build_plan(hub)

    def claim_daily(self, hub: Hub, at: str = "2026-12-22T10:12:00", qoder_at: str | None = None) -> None:
        for tool_id in ("workbuddy", "trae-cn", "qoder-cn"):
            hub.store.add_claim(tool_id, (qoder_at or at) if tool_id == "qoder-cn" else at)

    def test_before_slot_and_period_boundary(self):
        hub, plan = self.plan()  # 周二 09:00：workbuddy / trae-cn 本轮从 00:00 开始；qoder-cn 从 10:00 开始
        workbuddy, trae, qoder, zcode = (item(plan, t) for t in ("workbuddy", "trae-cn", "qoder-cn", "zcode"))
        self.assertEqual((trae["state"], trae["reason"], trae["kind"]), ("scheduled", "", "daily"))
        self.assertEqual((trae["scheduled_at"], trae["next_at"]), ("2026-12-22T10:10:00",) * 2)
        self.assertEqual((workbuddy["state"], workbuddy["next_at"]), ("scheduled", "2026-12-22T10:10:00"))
        # qoder-cn 仍处于 10:00 开始的上一轮（12-21），其计划时刻 12-21 10:10 已过且未领 → 现在就该运行
        self.assertEqual((qoder["state"], qoder["reason"], qoder["scheduled_at"]), ("due", "never_run", "2026-12-21T10:10:00"))
        self.assertEqual((zcode["state"], zcode["kind"], zcode["next_at"]), ("not_open", "batch", "2026-12-25T21:05:00"))
        self.assertEqual((plan["runnable"], plan["next_run_at"], plan["next_run_reason"]), (["qoder-cn"], "2026-12-22T09:00:00", "missed_or_due"))
        self.assertFalse(plan["busy"])
        # 领过之后：本轮全部完成，下次运行 = 明天 10:10
        self.claim_daily(hub, qoder_at="2026-12-21T10:12:00")
        plan = build_plan(hub)
        self.assertEqual((item(plan, "qoder-cn")["state"], item(plan, "qoder-cn")["next_at"]), ("claimed", "2026-12-22T10:10:00"))
        # 10:05：qoder-cn 已进入新一轮（10:00 起），上一轮的领取记录不再算数；三个每日型工具都未到 10:10
        plan = build_plan(hub, parse_iso("2026-12-22T10:05:00"))
        self.assertEqual((item(plan, "qoder-cn")["state"], item(plan, "qoder-cn")["scheduled_at"]), ("scheduled", "2026-12-22T10:10:00"))
        self.claim_daily(hub, qoder_at="2026-12-22T10:00:30")
        plan = build_plan(hub, parse_iso("2026-12-22T10:05:00"))
        self.assertEqual(item(plan, "qoder-cn")["state"], "claimed")
        self.assertEqual((plan["next_run_at"], plan["next_run_reason"], plan["runnable"]), ("2026-12-23T10:10:00", "scheduled", []))
        self.assertIsNone(plan["command_preview"])

    def test_at_slot_without_any_run_is_due(self):
        hub, plan = self.plan(now="2026-12-22T10:10:00")
        trae = item(plan, "trae-cn")
        self.assertEqual((trae["state"], trae["reason"], trae["next_at"]), ("due", "never_run", "2026-12-22T10:10:00"))
        self.assertEqual(sorted(plan["runnable"]), ["qoder-cn", "trae-cn", "workbuddy"])
        self.assertEqual(plan["next_run_reason"], "missed_or_due")
        self.assertEqual(plan["command_preview"], "python3 -m app claim --all")
        self.assertIn("--dry-run", format_plan(plan))
        # 10:05：三个每日型工具都未到点，没有可运行项
        self.assertEqual(self.plan(now="2026-12-22T10:05:00", sub="b")[1]["runnable"], [])

    def test_run_before_slot_means_missed(self):
        hub, _ = self.plan(now="2026-12-22T11:00:00", sub="c")
        ran(hub, "2026-12-21T10:10:00", status="success", code="ok")
        trae = item(build_plan(hub), "trae-cn")
        self.assertEqual((trae["state"], trae["reason"]), ("missed", "run_before_slot"))
        self.assertEqual(trae["last_attempt_at"], "2026-12-21T10:10:00")
        self.assertEqual(trae["next_at"], "2026-12-22T11:00:00")

    def test_run_after_slot_without_claim_is_incomplete(self):
        hub, _ = self.plan(now="2026-12-22T11:00:00", sub="d")
        ran(hub, "2026-12-22T10:12:00")
        self.assertEqual(item(build_plan(hub), "trae-cn")["reason"], "incomplete")

    def test_catch_up_disabled_does_not_rerun_after_slot(self):
        hub, _ = self.plan(now="2026-12-22T11:00:00", sub="e", schedule={"claim_catch_up": False})
        ran(hub, "2026-12-22T10:12:00")
        trae = item(build_plan(hub), "trae-cn")
        self.assertEqual((trae["state"], trae["reason"]), ("attention", "catch_up_disabled"))
        self.assertNotIn("trae-cn", build_plan(hub)["runnable"])
        self.assertIn("补跑判定关闭", format_plan(build_plan(hub)))
        # 从未运行过的仍然算“到点”，不受补跑开关影响
        _, plan = self.plan(now="2026-12-22T11:00:00", sub="e2", schedule={"claim_catch_up": False})
        self.assertEqual(item(plan, "trae-cn")["state"], "due")

    def test_attention_blocks_catch_up_unless_retryable(self):
        hub, _ = self.plan(now="2026-12-22T11:00:00", sub="f")
        hub.store.set_attention("trae-cn", {"reason": "need_login", "code": "need_login", "retryable": False, "message": "需要登录", "at": "2026-12-22T10:11:00"})
        plan = build_plan(hub)
        trae = item(plan, "trae-cn")
        self.assertEqual((trae["state"], trae["reason"], trae["error_code"]), ("attention", "needs_attention", "need_login"))
        self.assertIsNone(trae["next_at"])
        self.assertNotIn("trae-cn", plan["runnable"])
        self.assertIn("需人工处理", format_plan(plan))
        hub.store.set_attention("trae-cn", {"reason": "rate_limited", "code": "rate_limited", "retryable": True, "message": "限流", "at": "2026-12-22T10:11:00"})
        trae = item(build_plan(hub), "trae-cn")
        self.assertEqual((trae["state"], trae["reason"], trae["error_code"]), ("missed", "retryable_error", "rate_limited"))

    def test_grace_period_expires_catch_up(self):
        sched = {"claim_grace_minutes": 30}
        hub, plan = self.plan(now="2026-12-22T11:00:00", sub="g", schedule=sched)
        trae = item(plan, "trae-cn")
        self.assertEqual((trae["state"], trae["reason"], trae["next_at"]), ("expired", "grace_elapsed", None))
        self.assertNotIn("trae-cn", plan["runnable"])
        self.assertIn("宽限期 30 分钟", format_plan(plan))
        _, plan = self.plan(now="2026-12-22T10:30:00", sub="g2", schedule=sched)
        self.assertEqual(item(plan, "trae-cn")["state"], "due")

    def test_claimed_next_run_crosses_day_month_and_year(self):
        hub, _ = self.plan(now="2026-12-22T23:30:00", sub="h")
        self.claim_daily(hub, qoder_at="2026-12-22T10:05:00")
        self.assertEqual(item(build_plan(hub), "trae-cn")["next_at"], "2026-12-23T10:10:00")
        hub, _ = self.plan(now="2026-12-31T23:30:00", sub="h2")
        self.claim_daily(hub, at="2026-12-31T10:12:00", qoder_at="2026-12-31T10:05:00")
        plan = build_plan(hub)
        trae = item(plan, "trae-cn")
        self.assertEqual((trae["state"], trae["next_at"]), ("claimed", "2027-01-01T10:10:00"))
        self.assertEqual(item(plan, "qoder-cn")["next_at"], "2027-01-01T10:10:00")
        self.assertEqual((plan["next_run_at"], plan["next_run_reason"], plan["runnable"]), ("2027-01-01T10:10:00", "scheduled", []))

    def test_per_tool_override_and_empty_claim_at(self):
        sched = {"claim_at": "", "claim_per_tool": {"trae-cn": "00:10"}}
        hub, plan = self.plan(sub="i", schedule=sched)
        trae, workbuddy = item(plan, "trae-cn"), item(plan, "workbuddy")
        self.assertEqual((trae["state"], trae["scheduled_at"]), ("due", "2026-12-22T00:10:00"))
        self.assertEqual((workbuddy["state"], workbuddy["reason"], workbuddy["scheduled_at"]), ("unknown", "no_claim_at", None))
        self.assertIsNone(plan["settings"]["claim_at"])
        self.assertIn("（未设置）", format_plan(plan))
        hub, _ = self.plan(now="2026-12-22T23:50:00", sub="i2", schedule=sched)
        hub.store.add_claim("trae-cn", "2026-12-22T00:12:00")
        self.assertEqual(item(build_plan(hub), "trae-cn")["next_at"], "2026-12-23T00:10:00")

    def test_batch_tool_slot_uses_batch_offset(self):
        zone = ZoneInfo("Asia/Shanghai")
        for now, offset, expected in (("2026-12-26T00:02:00", 5, "2026-12-26T00:05:00"), ("2027-01-02T00:02:00", 15, "2027-01-02T00:15:00")):
            with mock.patch.object(ZcodeAdapter, "clock", lambda self, m=parse_iso(now).replace(tzinfo=zone): m):
                hub, plan = self.plan(now=now, sub=f"j{offset}", schedule={"batch_offset_minutes": offset})
                z = item(plan, "zcode")
                self.assertEqual((z["kind"], z["scheduled_at"], z["state"]), ("batch", expected, "scheduled"))
                self.assertEqual(z["next_at"], expected)

    def test_seeded_jitter_is_stable_and_bounded(self):
        sched = {"claim_jitter_seconds": 600}
        hub, plan = self.plan(sub="k", schedule=sched)
        trae = item(plan, "trae-cn")
        self.assertTrue(0 <= trae["jitter_seconds"] <= 600)
        self.assertEqual((parse_iso(trae["next_at"]) - parse_iso(trae["scheduled_at"])).total_seconds(), trae["jitter_seconds"])
        self.assertEqual(item(build_plan(hub), "trae-cn")["next_at"], trae["next_at"])  # 同日多次预览一致
        self.assertEqual(plan["settings"]["claim_jitter_seconds"], 600)
        self.assertIn("抖动 0–600s", format_plan(plan))
        _, plain = self.plan(sub="k2")
        self.assertEqual((item(plain, "trae-cn")["jitter_seconds"], item(plain, "trae-cn")["next_at"]), (0.0, "2026-12-22T10:10:00"))

    def test_busy_when_claim_lock_is_held(self):
        hub, _ = self.plan(sub="l")
        self.assertFalse(build_plan(hub)["busy"])
        with ClaimLock(hub.config.data_file.parent / "claim.lock"):
            busy = build_plan(hub)
        self.assertTrue(busy["busy"])
        self.assertIn("冲突", format_plan(busy))
        self.assertFalse(build_plan(hub)["busy"])

    def test_empty_and_all_disabled(self):
        disabled = {tool_id: {"enabled": False} for tool_id in ("workbuddy", "qoder-cn", "trae-cn", "zcode")}
        _, plan = self.plan(sub="m", tools=disabled)
        self.assertEqual((plan["items"], plan["runnable"], plan["next_run_at"], plan["next_run_reason"]), ([], [], None, "none"))
        self.assertIn("下次运行：（无）", format_plan(plan))


class PlanCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data_path = self.root / "data" / "credits.json"
        env = {"AICH_CONFIG": str(self.root / "config.json"), "AICH_DATA_FILE": str(self.data_path), "AICH_LOG_FILE": str(self.root / "app.log")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        browser = mock.patch("webbrowser.open", return_value=True)
        browser.start()
        self.addCleanup(browser.stop)

    def _run(self, *args) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = main(list(args))
        return code, out.getvalue()

    def _snapshot(self) -> bytes | None:
        return self.data_path.read_bytes() if self.data_path.exists() else None

    def test_table_json_and_schedule_preview_never_write_store(self):
        freeze_clock(self, "2026-12-22T10:05:00")  # 三个每日型工具都未到 10:10
        code, out = self._run("plan")
        self.assertEqual(code, 0)
        self.assertIn("调度计划", out)
        self.assertIn("trae-cn", out)
        self.assertIn("不会启动客户端", out)
        code, preview = self._run("schedule", "--preview")
        self.assertEqual((code, preview), (0, out))
        code, out = self._run("plan", "--json")
        self.assertEqual(code, 0)
        plan = json.loads(out)
        self.assertEqual((plan["next_run_at"], plan["next_run_reason"], plan["runnable"]), ("2026-12-22T10:10:00", "scheduled", []))
        self.assertEqual({i["tool_id"] for i in plan["items"]}, {"workbuddy", "qoder-cn", "trae-cn", "zcode"})
        self.assertIsNone(plan["dry_run"])
        self.assertFalse(self.data_path.exists())

    def test_dry_run_only_handles_runnable_tools_and_never_writes_store(self):
        freeze_clock(self, "2026-12-22T10:10:00")
        outcome = ClaimOutcome(ClaimStatus.WOULD_CLAIM, "识别为未领取", {"clicked": False})
        with mock.patch.object(Hub, "claim", return_value=outcome) as claim:
            code, out = self._run("plan", "--dry-run", "--json")
        self.assertEqual(code, 0)
        plan = json.loads(out)
        self.assertEqual(sorted(plan["runnable"]), ["qoder-cn", "trae-cn", "workbuddy"])
        self.assertEqual(sorted(c.args[0] for c in claim.call_args_list), sorted(plan["runnable"]))
        self.assertTrue(all(c.kwargs.get("dry_run") is True for c in claim.call_args_list))
        self.assertEqual([r["status"] for r in plan["dry_run"]], ["would_claim"] * 3)
        self.assertTrue(all(r["clicked"] is False for r in plan["dry_run"]))
        self.assertFalse(self.data_path.exists())
        with mock.patch.object(Hub, "claim", return_value=outcome) as claim:
            code, out = self._run("plan", "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(claim.call_count, 3)
        self.assertIn("[dry-run would_claim] trae-cn（未点击）", out)
        self.assertFalse(self.data_path.exists())

    def test_dry_run_before_slot_does_nothing(self):
        freeze_clock(self, "2026-12-22T10:05:00")
        with mock.patch.object(Hub, "claim") as claim:
            code, out = self._run("plan", "--dry-run", "--json")
        self.assertEqual(code, 0)
        claim.assert_not_called()
        self.assertIsNone(json.loads(out)["dry_run"])


if __name__ == "__main__":
    unittest.main()
