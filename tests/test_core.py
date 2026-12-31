"""时间解析、刷新周期、提醒时间、状态构建（今日状态/刷新时间计算）。"""
from __future__ import annotations

import unittest
from datetime import datetime, time, timedelta

try:
    from .helpers import discover
except ImportError:  # pragma: no cover
    from helpers import discover

discover()

from app.adapters import BaseAdapter, get_adapter  # noqa: E402
from app.core import (  # noqa: E402
    build_status,
    display_width,
    fmt_dt,
    humanize_delta,
    pad,
    parse_hhmm,
    parse_iso,
    period_bounds,
    reminder_datetime,
    to_iso,
)


class TimeParsingTests(unittest.TestCase):
    def test_parse_hhmm(self):
        self.assertEqual(parse_hhmm("10:00"), time(10, 0))
        self.assertEqual(parse_hhmm("9:5"), time(9, 5))
        self.assertEqual(parse_hhmm("00:00:30"), time(0, 0, 30))
        self.assertIsNone(parse_hhmm(None))
        self.assertIsNone(parse_hhmm(""))
        self.assertIsNone(parse_hhmm("   "))
        with self.assertRaises(ValueError):
            parse_hhmm("25:00")
        with self.assertRaises(ValueError):
            parse_hhmm("abc")

    def test_iso_roundtrip(self):
        dt = datetime(2026, 12, 22, 9, 30, 0)
        self.assertEqual(parse_iso(to_iso(dt)), dt)
        self.assertEqual(fmt_dt("2026-12-22T09:30:00"), "2026-12-22 09:30")
        self.assertEqual(fmt_dt(None), "--")

    def test_humanize_delta(self):
        self.assertEqual(humanize_delta(0), "刚刚")
        self.assertEqual(humanize_delta(30), "不到 1 分钟")
        self.assertEqual(humanize_delta(5 * 60), "5 分钟")
        self.assertEqual(humanize_delta(3 * 3600 + 5 * 60), "3 小时 5 分")
        self.assertEqual(humanize_delta(2 * 86400 + 3 * 3600), "2 天 3 小时")

    def test_display_width_and_pad(self):
        self.assertEqual(display_width("abc"), 3)
        self.assertEqual(display_width("国内版"), 6)
        self.assertEqual(pad("国内", 6), "国内  ")
        self.assertEqual(len(pad("abcdef", 3)), 6)


class PeriodTests(unittest.TestCase):
    def test_period_before_refresh_belongs_to_previous_day(self):
        now = datetime(2026, 12, 22, 9, 0)          # 10:00 刷新 → 仍是 12-21 这轮
        start, end = period_bounds(now, time(10, 0))
        self.assertEqual(start, datetime(2026, 12, 21, 10, 0))
        self.assertEqual(end, datetime(2026, 12, 22, 10, 0))

    def test_period_at_or_after_refresh_is_today(self):
        start, end = period_bounds(datetime(2026, 12, 22, 10, 0), time(10, 0))
        self.assertEqual(start, datetime(2026, 12, 22, 10, 0))
        self.assertEqual(end, datetime(2026, 12, 23, 10, 0))

    def test_midnight_refresh(self):
        start, end = period_bounds(datetime(2026, 12, 22, 0, 0), time(0, 0))
        self.assertEqual(start, datetime(2026, 12, 22, 0, 0))
        self.assertEqual(end, datetime(2026, 12, 23, 0, 0))
        start, _ = period_bounds(datetime(2026, 12, 22, 23, 59, 59), time(0, 0))
        self.assertEqual(start, datetime(2026, 12, 22, 0, 0))

    def test_month_and_year_rollover(self):
        start, end = period_bounds(datetime(2027, 1, 1, 3, 0), time(10, 0))
        self.assertEqual(start, datetime(2026, 12, 31, 10, 0))
        self.assertEqual(end, datetime(2027, 1, 1, 10, 0))

    def test_reminder_datetime_within_period(self):
        # 10:00 刷新，10:05 提醒 → 当天 10:05
        self.assertEqual(reminder_datetime(datetime(2026, 12, 21, 10, 0), time(10, 5)), datetime(2026, 12, 21, 10, 5))
        # 提醒时刻早于刷新时刻 → 顺延到周期内的下一次（次日）
        self.assertEqual(reminder_datetime(datetime(2026, 12, 21, 10, 0), time(9, 0)), datetime(2026, 12, 22, 9, 0))
        # 00:00 刷新，09:30 提醒 → 当天
        self.assertEqual(reminder_datetime(datetime(2026, 12, 22, 0, 0), time(9, 30)), datetime(2026, 12, 22, 9, 30))


class _Tool:
    """最小的适配器替身，便于构造任意元数据。"""

    def __init__(self, **attrs):
        self.id = attrs.get("id", "t")
        self.name = attrs.get("name", "T")
        self.daily_amount = attrs.get("daily_amount", 100)
        self.refresh_time = attrs.get("refresh_time")
        self.claim_steps = attrs.get("claim_steps", ("s",))
        self.expiry_days = attrs.get("expiry_days")
        self.launch_hints = {}


def _status(adapter, tool_data=None, now="2026-12-22T09:00:00", default_refresh="00:00", tool_cfg=None):
    return build_status(
        adapter,
        tool_data or {},
        now=parse_iso(now),
        default_refresh=default_refresh,
        tool_cfg=tool_cfg or {},
    )


class BuildStatusTests(unittest.TestCase):
    def test_qoder_claim_yesterday_afternoon_counts_for_current_period(self):
        qoder = get_adapter("qoder-cn")
        status = _status(qoder, {"claims": [{"claimed_at": "2026-12-21T15:00:00", "source": "web"}]}, now="2026-12-22T09:00:00")
        self.assertTrue(status["claimed"])
        self.assertEqual(status["period_start"], "2026-12-21T10:00:00")
        self.assertEqual(status["period_end"], "2026-12-22T10:00:00")
        self.assertEqual(status["next_claim_at"], "2026-12-22T10:00:00")
        self.assertEqual(status["seconds_to_refresh"], 3600)
        self.assertEqual(status["refresh_time"], "10:00")
        self.assertTrue(status["refresh_time_known"])

    def test_qoder_claim_before_yesterday_refresh_is_expired(self):
        qoder = get_adapter("qoder-cn")
        status = _status(qoder, {"claims": [{"claimed_at": "2026-12-21T09:30:00", "source": "web"}]}, now="2026-12-22T09:00:00")
        self.assertFalse(status["claimed"])
        self.assertEqual(status["last_claim_at"], "2026-12-21T09:30:00")
        self.assertEqual(status["next_claim_at"], "2026-12-22T09:00:00")  # 现在可领

    def test_qoder_new_period_starts_exactly_at_refresh(self):
        qoder = get_adapter("qoder-cn")
        status = _status(qoder, {"claims": [{"claimed_at": "2026-12-21T15:00:00", "source": "web"}]}, now="2026-12-22T10:00:00")
        self.assertFalse(status["claimed"])
        self.assertEqual(status["period_start"], "2026-12-22T10:00:00")

    def test_unknown_refresh_uses_default_midnight(self):
        trae = get_adapter("trae-cn")
        status = _status(trae, {"claims": [{"claimed_at": "2026-12-21T23:59:59", "source": "cli"}]}, now="2026-12-22T09:00:00")
        self.assertFalse(status["claimed"])  # 昨晚的记录不算今天
        self.assertFalse(status["refresh_time_known"])
        self.assertEqual(status["effective_refresh_time"], "00:00")
        status = _status(trae, {"claims": [{"claimed_at": "2026-12-22T00:00:00", "source": "cli"}]}, now="2026-12-22T09:00:00")
        self.assertTrue(status["claimed"])
        self.assertEqual(status["claimed_source"], "cli")

    def test_default_refresh_can_be_changed(self):
        trae = get_adapter("trae-cn")
        status = _status(trae, {"claims": [{"claimed_at": "2026-12-22T05:00:00", "source": "cli"}]}, now="2026-12-22T09:00:00", default_refresh="08:00")
        self.assertFalse(status["claimed"])
        self.assertEqual(status["effective_refresh_time"], "08:00")

    def test_balance_and_launch_fields(self):
        wb = get_adapter("workbuddy")
        tool_data = {"claims": [], "balance": {"amount": 350, "updated_at": "2026-12-21T20:00:00"}}
        status = _status(wb, tool_data, tool_cfg={"launch_command": " open ", "launch_args": ["-a", "WorkBuddy"]})
        self.assertEqual(status["balance"], 350)
        self.assertEqual(status["balance_updated_at"], "2026-12-21T20:00:00")
        self.assertTrue(status["launch_configured"])
        self.assertEqual(status["launch_command"], "open")
        self.assertIsNone(status["expires_at"])
        self.assertFalse(_status(wb, tool_data)["launch_configured"])
        self.assertEqual(_status(wb, {"claims": []})["balance"], None)

    def test_expiry_days_from_config_or_adapter(self):
        wb = get_adapter("workbuddy")
        claims = {"claims": [{"claimed_at": "2026-12-22T08:00:00", "source": "web"}]}
        status = _status(wb, claims, tool_cfg={"expiry_days": 7})
        self.assertEqual(status["expiry_days"], 7)
        self.assertEqual(status["expires_at"], "2026-12-29T08:00:00")
        self.assertEqual(status["seconds_to_expire"], 7 * 86400 - 3600)
        adapter = _Tool(id="x", name="X", expiry_days=1)
        status = _status(adapter, {"claims": [{"claimed_at": "2026-12-22T08:00:00", "source": "web"}]})
        self.assertEqual(status["expires_at"], "2026-12-23T08:00:00")

    def test_expiry_survives_period_rollover(self):
        """日切后“本轮已领”消失，但上一轮领的积分仍在有效期内：到期时间继续按最近一次领取估算。"""
        wb = get_adapter("workbuddy")
        claims = {"claims": [{"claimed_at": "2026-12-20T08:00:00", "source": "web"}, {"claimed_at": "2026-12-22T08:00:00", "source": "web"}]}
        status = _status(wb, claims, now="2026-12-24T09:00:00", tool_cfg={"expiry_days": 7})
        self.assertFalse(status["claimed"])
        self.assertEqual((status["expires_at"], status["seconds_to_expire"]), ("2026-12-29T08:00:00", 5 * 86400 - 3600))
        # 未来时间的记录（时钟回拨）不参与估算
        future = {"claims": [{"claimed_at": "2026-12-30T08:00:00", "source": "web"}]}
        self.assertIsNone(_status(wb, future, now="2026-12-24T09:00:00", tool_cfg={"expiry_days": 7})["expires_at"])

    def test_bad_records_are_ignored(self):
        wb = get_adapter("workbuddy")
        status = _status(wb, {"claims": [{"claimed_at": "not-a-date"}, "garbage", None, {"claimed_at": "2026-12-22T07:00:00"}]})
        self.assertTrue(status["claimed"])
        self.assertEqual(status["claimed_today_at"], "2026-12-22T07:00:00")

    def test_attention_is_passed_through(self):
        wb = get_adapter("workbuddy")
        status = _status(wb, {"claims": [], "attention": {"reason": "need_captcha", "message": "请在客户端完成验证码"}})
        self.assertEqual(status["attention"]["reason"], "need_captcha")

    def test_status_is_json_serializable_with_required_keys(self):
        import json

        for adapter in ("workbuddy", "qoder-cn", "trae-cn"):
            status = _status(get_adapter(adapter))
            json.dumps(status, ensure_ascii=False)
            for key in ("id", "name", "daily_amount", "refresh_time", "effective_refresh_time", "claimed", "next_refresh_at", "next_claim_at", "claim_steps", "balance", "expires_at"):
                self.assertIn(key, status)


if __name__ == "__main__":
    unittest.main()
