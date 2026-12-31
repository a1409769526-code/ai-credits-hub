"""历史统计 / 导出、临期清单、失败通知（app/stats.py、Hub.expiry_list / _notify_failures）：只读与 mock，不触发领取。"""
from __future__ import annotations

import csv
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:
    from .helpers import discover, freeze_clock, make_hub
except ImportError:  # pragma: no cover
    from helpers import discover, freeze_clock, make_hub

discover()

from app.adapters.base import ClaimOutcome, ClaimStatus  # noqa: E402
from app.cli import main  # noqa: E402
from app.config import DEFAULTS, ConfigError, load_config  # noqa: E402
from app.hub import Hub  # noqa: E402
from app.stats import CSV_COLUMNS, build_stats, claim_records, export_data, format_stats, run_records  # noqa: E402
from app import stats as stats_mod  # noqa: E402
from app.store import Store  # noqa: E402

NOW = "2026-12-22T12:00:00"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.counter = 0

    def dir(self) -> str:
        self.counter += 1
        path = Path(self.tmp.name, f"case{self.counter}")
        path.mkdir(parents=True, exist_ok=True)
        return str(path)

    def hub(self, now: str = NOW, **overrides) -> Hub:
        return make_hub(self.dir(), now=now, **overrides)

    def seed(self, hub: Hub) -> None:
        hub.store.add_claim("trae-cn", "2026-12-20T10:06:00", source="auto")
        hub.store.add_claim("trae-cn", "2026-12-21T10:07:00", source="manual")
        hub.store.add_claim("trae-cn", "2026-12-22T10:08:00", source="auto")
        hub.store.add_claim("workbuddy", "2026-12-22T10:09:00", source="manual")
        hub.store.add_run({"at": "2026-12-21T10:05:00", "tools": ["trae-cn"], "results": {"trae-cn": {"status": "error", "code": "rate_limited"}}})
        hub.store.add_run({"at": "2026-12-22T10:05:00", "tools": ["trae-cn", "zcode"], "results": {"trae-cn": {"status": "success", "code": "ok"}, "zcode": {"status": "not_open", "code": ""}}})
        hub.store.add_run({"at": "2026-12-22T10:06:00", "tools": ["workbuddy"], "results": {"workbuddy": {"status": "need_login", "code": "need_login"}}})


class StatsTests(Base):
    def test_empty_store(self):
        hub = self.hub()
        stats = build_stats(hub)
        self.assertEqual(stats["summary"], {"claims": 0, "claim_days": 0, "current_streak_days": 0, "first_claim_at": None, "last_claim_at": None, "attempts": 0, "ok": 0, "failed": 0, "success_rate": None})
        self.assertEqual((stats["per_tool"], stats["per_day"], stats["failure_reasons"], stats["sources"]), ([], [], [], {}))
        self.assertEqual(stats["days"], None)
        self.assertNotIn("claims", stats)
        self.assertIn("暂无领取与运行记录", format_stats(stats))

    def test_counts_success_rate_and_failure_reasons(self):
        hub = self.hub()
        self.seed(hub)
        stats = build_stats(hub)
        summary = stats["summary"]
        self.assertEqual((summary["claims"], summary["claim_days"], summary["current_streak_days"]), (4, 3, 3))
        self.assertEqual((summary["first_claim_at"], summary["last_claim_at"]), ("2026-12-20T10:06:00", "2026-12-22T10:09:00"))
        # 3 次有效尝试：success / need_login / rate_limited；not_open 未做任何尝试，不计入
        self.assertEqual((summary["attempts"], summary["ok"], summary["failed"], summary["success_rate"]), (3, 1, 2, 0.3333))
        by_id = {entry["tool_id"]: entry for entry in stats["per_tool"]}
        self.assertEqual((by_id["trae-cn"]["claims"], by_id["trae-cn"]["attempts"], by_id["trae-cn"]["ok"], by_id["trae-cn"]["success_rate"]), (3, 2, 1, 0.5))
        self.assertEqual((by_id["workbuddy"]["failed"], by_id["workbuddy"]["success_rate"]), (1, 0.0))
        self.assertEqual(by_id["zcode"]["skipped"], 1)  # not_open 单独计数
        self.assertEqual({(r["code"], r["count"]) for r in stats["failure_reasons"]}, {("need_login", 1), ("rate_limited", 1)})
        self.assertTrue(all(r["label"] for r in stats["failure_reasons"]))
        self.assertEqual(stats["sources"], {"auto": 2, "manual": 2})
        self.assertEqual([d["date"] for d in stats["per_day"]], ["2026-12-20", "2026-12-21", "2026-12-22"])
        self.assertEqual(stats["per_day"][-1], {"date": "2026-12-22", "claims": 2, "attempts": 2, "ok": 1, "failed": 1})
        text = format_stats(stats)
        self.assertIn("成功率 33.3%", text)
        self.assertIn("按工具", text)
        self.assertIn("need_login", text)
        self.assertIn("auto 2，manual 2", text)

    def test_streak_breaks_on_missed_day(self):
        hub = self.hub()
        hub.store.add_claim("trae-cn", "2026-12-20T10:06:00")
        hub.store.add_claim("trae-cn", "2026-12-22T10:08:00")  # 12-21 没领：连续天数只有 1
        self.assertEqual(build_stats(hub)["summary"]["current_streak_days"], 1)
        hub = self.hub(now="2026-12-23T12:00:00")
        hub.store.add_claim("trae-cn", "2026-12-22T10:08:00")
        self.assertEqual(build_stats(hub)["summary"]["current_streak_days"], 1)  # 今天还没领：从昨天起算

    def test_days_window_and_malformed_records(self):
        hub = self.hub()
        self.seed(hub)
        stats = build_stats(hub, days=1)
        self.assertEqual((stats["days"], stats["since"]), (1, "2026-12-21T12:00:00"))
        self.assertEqual((stats["summary"]["claims"], stats["summary"]["attempts"]), (2, 2))
        self.assertEqual(build_stats(hub, days=0)["summary"]["claims"], 4)  # 非正数 = 不限
        self.assertEqual([r["at"] for r in claim_records(hub)], ["2026-12-22T10:09:00", "2026-12-22T10:08:00", "2026-12-21T10:07:00", "2026-12-20T10:06:00"])
        self.assertEqual(len(run_records(hub)), 4)
        # 损坏 / 缺字段的记录被跳过而不是抛异常
        hub.store.add_run({"at": "not-a-date", "tools": ["trae-cn"], "results": {"trae-cn": {"status": "success"}}})
        hub.store.add_run({"at": "2026-12-22T11:00:00", "tools": ["trae-cn"], "results": {"trae-cn": "oops"}})
        hub.store._data["tools"]["trae-cn"]["claims"].append({"claimed_at": "garbage"})
        self.assertEqual(len(run_records(hub)), 5)
        self.assertEqual(len(claim_records(hub)), 4)

    def test_export_csv_json_and_formula_guard(self):
        hub = self.hub()
        self.seed(hub)
        hub.store.add_claim("ghost-tool", "2026-12-22T11:00:00")  # 已卸载 / 未注册的工具：保留历史，名称退回 ID
        text = export_data(hub, fmt="csv")
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(rows[0], list(CSV_COLUMNS))
        self.assertEqual(len(rows), 1 + 5 + 4)
        self.assertIn(["claim", "2026-12-22T11:00:00", "2026-12-22", "ghost-tool", "ghost-tool", "claimed", "", "manual"], rows)
        self.assertTrue(all(len(row) == len(CSV_COLUMNS) for row in rows))
        payload = json.loads(export_data(hub, fmt="json", days=1))
        self.assertEqual((payload["days"], len(payload["claims"]), len(payload["runs"])), (1, 3, 3))  # not_open 的运行也导出，但不算尝试
        self.assertEqual(payload["summary"]["attempts"], 2)
        self.assertEqual(stats_mod._csv_safe("=cmd|' /C' calc'!A0"), "'=cmd|' /C' calc'!A0")
        self.assertEqual([stats_mod._csv_safe(v) for v in ("+1", "-1", "@x", "2026-12-22", "trae-cn", 5)], ["'+1", "'-1", "'@x", "2026-12-22", "trae-cn", "5"])

    def test_config_validation_for_new_keys(self):
        path = Path(self.dir()) / "config.json"

        def load(data: dict):
            path.write_text(json.dumps(data), encoding="utf-8")
            return load_config(path)

        self.assertEqual(load({"schedule": {"notify_failure": True}, "tools": {"trae-cn": {"expiry_remind_hours": 48}}}).schedule["notify_failure"], True)
        self.assertEqual(DEFAULTS["schedule"]["notify_failure"], False)  # 默认关闭
        self.assertIsNone(DEFAULTS["tools"].get("trae-cn", {}).get("expiry_remind_hours"))
        for data in ({"schedule": {"notify_failure": "yes"}}, {"tools": {"trae-cn": {"expiry_remind_hours": 0}}}, {"tools": {"trae-cn": {"expiry_remind_hours": True}}}):
            with self.subTest(data=data), self.assertRaises(ConfigError):
                load(data)


class CliStatsTests(Base):
    def setUp(self):
        super().setUp()
        self.root = Path(self.dir())
        self.data_path = Path(self.root) / "data" / "credits.json"
        env = {"AICH_CONFIG": str(self.root / "config.json"), "AICH_DATA_FILE": str(self.data_path), "AICH_LOG_FILE": str(self.root / "app.log")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        freeze_clock(self, NOW)

    def _run(self, *args) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = main(list(args))
        return code, out.getvalue()

    def test_stats_and_export_commands(self):
        code, out = self._run("stats")
        self.assertEqual((code, out.strip().splitlines()[-1]), (0, "暂无领取与运行记录。"))
        store = Store(self.data_path)
        store.add_claim("trae-cn", "2026-12-22T10:08:00", source="auto")
        store.add_run({"at": "2026-12-22T10:06:00", "tools": ["trae-cn"], "results": {"trae-cn": {"status": "success", "code": "ok"}}})
        code, out = self._run("stats")
        self.assertEqual(code, 0)
        self.assertIn("成功率 100.0%", out)
        code, out = self._run("stats", "--json", "--days", "7")
        stats = json.loads(out)
        self.assertEqual((stats["days"], stats["summary"]["claims"], stats["summary"]["success_rate"]), (7, 1, 1.0))
        code, out = self._run("export")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[0], ",".join(CSV_COLUMNS))
        target = self.root / "out" / "history.csv"
        target.parent.mkdir()
        code, out = self._run("export", "--out", str(target))
        self.assertEqual(code, 0)
        self.assertIn("已导出 CSV", out)
        self.assertTrue(target.read_bytes().startswith(b"\xef\xbb\xbf"))  # BOM：表格软件按 UTF-8 识别
        code, out = self._run("export", "--format", "json")
        self.assertEqual(json.loads(out)["summary"]["attempts"], 1)

    def test_expiry_command_threshold_override_and_expired(self):
        config = self.root / "config.json"
        config.write_text(json.dumps({"tools": {"trae-cn": {"expiry_days": 7, "expiry_remind_hours": 200}, "workbuddy": {"expiry_days": 7}}}), encoding="utf-8")
        store = Store(self.data_path)
        store.add_claim("trae-cn", "2026-12-22T10:08:00")  # 7 天后到期：2026-12-29 10:08
        store.add_claim("workbuddy", "2026-12-22T10:09:00")
        code, out = self._run("expiry")  # 不带 --hours：各工具用自己的阈值（trae-cn 200 小时，workbuddy 默认 24）
        self.assertEqual((code, out.strip().splitlines()[:2]), (0, ["临期清单 · 2026-12-22 12:00：1 项（其中已到期 0 项）", "  [剩 6 天 22 小时] trae-cn · 到期 2026-12-29 10:08 · 阈值 200 小时"]))
        code, out = self._run("expiry", "--hours", "200")
        self.assertEqual(code, 0)
        self.assertIn("2 项", out)
        code, out = self._run("expiry", "--json")
        self.assertEqual([i["tool_id"] for i in json.loads(out)["items"]], ["trae-cn"])  # JSON 同样按各工具阈值
        code, out = self._run("expiry", "--hours", "200", "--json")
        listing = json.loads(out)
        self.assertEqual([i["tool_id"] for i in listing["items"]], ["trae-cn", "workbuddy"])  # 剩余时间短的在前
        self.assertEqual(listing["hours"], 200.0)
        freeze_clock(self, "2026-12-29T12:00:00")
        code, out = self._run("expiry", "--json")
        listing = json.loads(out)
        self.assertEqual((listing["count"], listing["expired"]), (2, 2))
        self.assertTrue(all(i["expired"] for i in listing["items"]))
        code, out = self._run("expiry", "--hours", "200")
        self.assertIn("已到期", out)

    def test_expiry_list_per_tool_threshold_feeds_reminders(self):
        hub = self.hub(tools={"trae-cn": {"expiry_days": 7, "expiry_remind_hours": 200}, "workbuddy": {"expiry_days": 7}})
        hub.store.add_claim("trae-cn", "2026-12-22T10:08:00")
        hub.store.add_claim("workbuddy", "2026-12-22T10:09:00")
        self.assertEqual(hub.expiry_hours("trae-cn"), 200.0)
        self.assertEqual(hub.expiry_hours("workbuddy"), 24.0)
        ids = [i["tool_id"] for i in hub.expiry_list()["items"]]
        self.assertEqual(ids, ["trae-cn"])
        self.assertEqual([i["tool_id"] for i in hub.expiry_list(hours=200)["items"]], ["trae-cn", "workbuddy"])
        self.assertEqual(hub.expiry_list()["items"][0]["expires_at"], "2026-12-29T10:08:00")
        kinds = {(r.tool_id, r.kind) for r in hub.due_reminders() if r.kind == "expiry"}
        self.assertEqual(kinds, {("trae-cn", "expiry")})
        hub = self.hub(tools={"trae-cn": {"expiry_days": 7}})
        hub.store.add_claim("trae-cn", "2026-12-22T10:08:00")
        self.assertEqual(hub.expiry_list()["items"], [])
        self.assertEqual([r.kind for r in hub.due_reminders() if r.kind == "expiry"], [])


class FailureNotifyTests(Base):
    SPEC = ["notify-send", "{name}", "{message}"]

    def test_default_off_dry_run_and_success_do_not_notify(self):
        for kwargs in ({"schedule": {"notify_command": self.SPEC}}, {"schedule": {"notify_command": self.SPEC, "notify_failure": True}}, {"schedule": {"notify_failure": True}}):
            with self.subTest(kwargs=kwargs):
                hub = self.hub(**kwargs)
                failing = ClaimOutcome(ClaimStatus.NEED_LOGIN, "请登录", {"reason_code": "need_login"})
                with mock.patch.object(Hub, "claim", return_value=failing), mock.patch("app.notify.subprocess.run") as run:
                    hub.run_claims(["trae-cn"], dry_run=True)
                run.assert_not_called()
                hub = self.hub(**kwargs)
                with mock.patch.object(Hub, "claim", return_value=ClaimOutcome(ClaimStatus.SUCCESS, "已领取")), mock.patch("app.notify.subprocess.run") as run:
                    hub.run_claims(["trae-cn"])
                    hub.run_claims(["zcode"])  # 冻结在周二：未开放，未做任何尝试
                run.assert_not_called()
        hub = self.hub(schedule={"notify_command": self.SPEC, "notify_failure": True})
        with mock.patch.object(Hub, "claim", return_value=ClaimOutcome(ClaimStatus.NEED_LOGIN, "请登录")), mock.patch("app.notify.subprocess.run") as run:
            hub.run_claims(["trae-cn"], dry_run=True)
        run.assert_not_called()
        self.assertEqual(hub.store.runs(), [])

    def test_failure_payload_is_redacted_and_only_failed_tools_are_sent(self):
        hub = self.hub(schedule={"notify_command": self.SPEC, "notify_failure": True})
        outcomes = {
            "trae-cn": ClaimOutcome(ClaimStatus.NEED_LOGIN, "请登录 user@example.com 后重试（机器 /home/alice/x）", {"reason_code": "need_login"}),
            "workbuddy": ClaimOutcome(ClaimStatus.SUCCESS, "已领取"),
            "qoder-cn": ClaimOutcome(ClaimStatus.ERROR, "导航失败", {"reason_code": "timeout"}),
        }
        with mock.patch.object(Hub, "claim", side_effect=lambda tool_id, **kw: outcomes[tool_id]), mock.patch("app.notify.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
            hub.run_claims(["trae-cn", "workbuddy", "qoder-cn"])
        self.assertEqual(run.call_count, 2)
        calls = {c.args[0][1]: c for c in run.call_args_list}  # notify-send 的第 2 个参数是工具名
        self.assertEqual(sorted(calls), sorted([hub.name_of("trae-cn"), hub.name_of("qoder-cn")]))
        self.assertNotIn(hub.name_of("workbuddy"), calls)
        payload = json.loads(calls[hub.name_of("trae-cn")].kwargs["input"])
        self.assertEqual((payload["event"], payload["tool"], payload["status"], payload["code"]), ("claim_failed", "trae-cn", "need_login", "need_login"))
        raw = calls[hub.name_of("trae-cn")].kwargs["input"]
        self.assertNotIn("user@example.com", raw)
        self.assertNotIn("/home/alice", raw)
        self.assertIn("[邮箱]", payload["message"])
        self.assertEqual(json.loads(calls[hub.name_of("qoder-cn")].kwargs["input"])["code"], "timeout")
        self.assertEqual(len(hub.store.runs()), 1)  # 运行记录照常写入，与通知无关

    def test_notify_failure_result_is_isolated(self):
        hub = self.hub(schedule={"notify_command": ["definitely-missing-binary-xyz", "{message}"], "notify_failure": True})
        hub._notify_sleep = lambda seconds: None
        with mock.patch.object(Hub, "claim", return_value=ClaimOutcome(ClaimStatus.NEED_LOGIN, "请登录", {"reason_code": "need_login"})):
            results = hub.run_claims(["trae-cn"])
        self.assertEqual(results[0].status, ClaimStatus.NEED_LOGIN)
        self.assertEqual(len(hub.store.runs()), 1)


if __name__ == "__main__":
    unittest.main()
