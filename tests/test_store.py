"""记录存储（JSON）：标记/撤销、余额、提醒标记、事件、持久化、损坏恢复、多进程同步。"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    from .helpers import PROJECT_ROOT, make_hub
except ImportError:  # pragma: no cover
    from helpers import PROJECT_ROOT, make_hub

from app.store import MAX_EVENTS, Store  # noqa: E402


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "data" / "credits.json"
        self.store = Store(self.path)

    def test_fresh_store_has_no_records(self):
        self.assertEqual(self.store.claims("workbuddy"), [])
        self.assertIsNone(self.store.reminder_marker("workbuddy", "claim"))
        self.assertEqual(self.store.events(), [])
        self.assertFalse(self.path.exists())  # 未写入前不创建文件

    def test_add_claim_persists_and_dedupes(self):
        first = self.store.add_claim("workbuddy", "2026-12-22T09:00:00", "web")
        self.assertEqual(first, {"claimed_at": "2026-12-22T09:00:00", "source": "web"})
        self.store.add_claim("workbuddy", "2026-12-22T09:00:00", "cli")  # 同一时间戳不重复
        self.assertEqual(len(self.store.claims("workbuddy")), 1)
        self.store.add_claim("workbuddy", "2026-12-21T09:00:00", "web")
        self.assertEqual([c["claimed_at"] for c in self.store.claims("workbuddy")], ["2026-12-21T09:00:00", "2026-12-22T09:00:00"])
        self.assertTrue(self.path.exists())
        self.assertFalse(self.path.with_name(self.path.name + ".tmp").exists())  # 临时文件已被替换

    def test_remove_claims_since(self):
        self.store.add_claim("workbuddy", "2026-12-21T09:00:00")
        self.store.add_claim("workbuddy", "2026-12-22T09:00:00")
        removed = self.store.remove_claims_since("workbuddy", "2026-12-22T00:00:00")
        self.assertEqual(removed, 1)
        self.assertEqual([c["claimed_at"] for c in self.store.claims("workbuddy")], ["2026-12-21T09:00:00"])
        self.assertEqual(self.store.remove_claims_since("workbuddy", "2026-12-22T00:00:00"), 0)

    def test_balance(self):
        self.store.set_balance("qoder-cn", 350, "2026-12-22T10:06:30")
        self.assertEqual(self.store.tool_data("qoder-cn")["balance"], {"amount": 350, "updated_at": "2026-12-22T10:06:30", "source": "manual", "verified": False})
        self.store.set_balance("zcode", 1000, "2026-12-22T11:30:00", unit="tokens")
        self.assertEqual(self.store.tool_data("zcode")["balance"]["unit"], "tokens")
        self.store.set_balance("qoder-cn", 250.5, "2026-12-22T11:00:00")
        self.assertEqual(self.store.tool_data("qoder-cn")["balance"]["amount"], 250.5)

    def test_attention(self):
        self.store.set_attention("trae-cn", {"reason": "need_login", "message": "请登录", "at": "2026-12-22T09:00:00"})
        self.assertEqual(self.store.tool_data("trae-cn")["attention"]["reason"], "need_login")
        self.store.set_attention("trae-cn", None)
        self.assertIsNone(self.store.tool_data("trae-cn")["attention"])

    def test_reminder_markers(self):
        self.store.set_reminder_marker("workbuddy", "claim", "2026-12-22T00:00:00")
        self.store.set_reminder_marker("workbuddy", "expiry", "2026-12-22T09:00:00")
        self.assertEqual(self.store.reminder_marker("workbuddy", "claim"), "2026-12-22T00:00:00")
        self.assertEqual(self.store.reminder_marker("workbuddy", "expiry"), "2026-12-22T09:00:00")
        self.assertIsNone(self.store.reminder_marker("qoder-cn", "claim"))

    def test_events_newest_first_and_capped(self):
        for index in range(MAX_EVENTS + 20):
            self.store.add_event("info", "test", f"事件 {index}", "workbuddy", f"2026-12-22T00:00:{index % 60:02d}")
        events = self.store.events(10)
        self.assertEqual(len(events), 10)
        self.assertEqual(events[0]["message"], f"事件 {MAX_EVENTS + 19}")
        self.assertEqual(self.store.events(100000)[0]["message"], f"事件 {MAX_EVENTS + 19}")
        self.assertEqual(len(json.loads(self.path.read_text(encoding="utf-8"))["events"]), MAX_EVENTS)
        self.assertEqual(events[0]["level"], "info")

    def test_reload_from_disk(self):
        self.store.add_claim("workbuddy", "2026-12-22T09:00:00", "web")
        self.store.set_balance("workbuddy", 100, "2026-12-22T09:01:00")
        self.store.set_reminder_marker("workbuddy", "claim", "p")
        self.store.add_event("info", "claimed", "ok", "workbuddy")
        reloaded = Store(self.path)
        self.assertEqual(reloaded.claims("workbuddy"), [{"claimed_at": "2026-12-22T09:00:00", "source": "web"}])
        self.assertEqual(reloaded.tool_data("workbuddy")["balance"]["amount"], 100)
        self.assertEqual(reloaded.reminder_marker("workbuddy", "claim"), "p")
        self.assertEqual(reloaded.events()[0]["message"], "ok")

    def test_tool_data_is_a_copy(self):
        self.store.add_claim("workbuddy", "2026-12-22T09:00:00", "web")
        data = self.store.tool_data("workbuddy")
        data["claims"].append({"claimed_at": "2030-01-01T00:00:00", "source": "web"})
        self.assertEqual(len(self.store.claims("workbuddy")), 1)

    def test_corrupt_file_is_quarantined(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{ this is not json", encoding="utf-8")
        store = Store(self.path)
        self.assertEqual(store.claims("workbuddy"), [])
        backups = list(self.path.parent.glob("credits.json.corrupt-*"))
        self.assertEqual(len(backups), 1)
        self.assertIn("not json", backups[0].read_text(encoding="utf-8"))
        self.assertFalse(self.path.exists())
        store.add_claim("workbuddy", "2026-12-22T09:00:00", "web")  # 可以继续正常写入
        self.assertEqual(len(Store(self.path).claims("workbuddy")), 1)

    def test_non_object_root_is_treated_as_corrupt(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("[1, 2, 3]", encoding="utf-8")
        self.assertEqual(Store(self.path).events(), [])
        self.assertEqual(len(list(self.path.parent.glob("credits.json.corrupt-*"))), 1)

    def test_partial_or_odd_data_is_tolerated(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "tools": {"workbuddy": {"claims": [{"claimed_at": "2026-12-22T09:00:00"}, "junk", 5], "balance": "oops", "attention": None}},
                    "reminders": {"workbuddy": {"claim": "x"}, "bad": 3},
                    "events": [{"at": "2026-12-22T09:00:00", "message": "ok"}, "junk"],
                }
            ),
            encoding="utf-8",
        )
        store = Store(self.path)
        self.assertEqual(store.claims("workbuddy"), [{"claimed_at": "2026-12-22T09:00:00", "source": "manual"}])
        self.assertIsNone(store.tool_data("workbuddy")["balance"])
        self.assertEqual(store.reminder_marker("workbuddy", "claim"), "x")
        self.assertEqual(len(store.events()), 1)

    def test_written_file_is_utf8_without_ascii_escaping(self):
        self.store.add_event("info", "claimed", "已标记领取", "workbuddy")
        self.assertIn("已标记领取", self.path.read_text(encoding="utf-8"))


class MultiProcessSyncTests(unittest.TestCase):
    """看板进程常驻时，``claim`` / ``mark`` 等命令行是另一个进程写同一个数据文件。

    2026-12-27 现场：12:40 ``claim --all`` 写入三端领取记录，常驻看板仍显示“0/3 本轮已领”；
    旧实现只在启动时读一次文件，之后每次写入都用内存旧数据整份覆盖——看板随手一次写入
    （调度标记 / 余额 / 网页标记）就会抹掉命令行刚写入的领取记录，“本轮已领”短路随之失效。
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "data" / "credits.json"
        self.dashboard = Store(self.path)  # 先启动、一直常驻的看板进程
        self.cli = Store(self.path)  # 之后运行的命令行进程（claim / mark）

    def test_dashboard_sees_writes_from_another_process(self):
        self.cli.add_claim("qoder-cn", "2026-12-27T12:40:16", "auto")
        self.cli.add_click("qoder-cn", "2026-12-27T12:40:16", "2026-12-27T10:00:00", "success")
        self.cli.set_attention("zcode", {"reason": "unknown", "message": "无法可靠识别领取状态", "at": "2026-12-27T12:40:36"})
        self.cli.add_event("info", "auto_claimed", "Qoder 国内版：适配器报告领取成功 +100", "qoder-cn", "2026-12-27T12:40:16")
        self.cli.set_reminder_marker("workbuddy", "claim", "2026-12-27T00:00:00")
        self.assertEqual(self.dashboard.claims("qoder-cn"), [{"claimed_at": "2026-12-27T12:40:16", "source": "auto"}])
        self.assertEqual(len(self.dashboard.clicks_since("qoder-cn", "2026-12-27T10:00:00")), 1)
        self.assertEqual(self.dashboard.tool_data("zcode")["attention"]["reason"], "unknown")
        self.assertEqual(self.dashboard.events()[0]["code"], "auto_claimed")
        self.assertEqual(self.dashboard.reminder_marker("workbuddy", "claim"), "2026-12-27T00:00:00")

    def test_dashboard_write_does_not_clobber_claims_from_another_process(self):
        self.assertEqual(self.dashboard.tool_data("workbuddy")["claims"], [])  # 看板读过一次：内存里是空数据
        self.cli.add_claim("workbuddy", "2026-12-27T12:40:11", "auto")
        self.cli.add_claim("qoder-cn", "2026-12-27T12:40:16", "auto")
        self.cli.add_click("qoder-cn", "2026-12-27T12:40:16", "2026-12-27T10:00:00", "success")
        # 看板进程随后写入：调度线程写提醒标记、用户录入余额
        self.dashboard.set_reminder_marker("workbuddy", "claim", "2026-12-27T00:00:00")
        self.dashboard.set_balance("trae-cn", 1667, "2026-12-27T12:50:00")
        on_disk = Store(self.path)
        self.assertEqual([c["claimed_at"] for c in on_disk.claims("workbuddy")], ["2026-12-27T12:40:11"])
        self.assertEqual([c["claimed_at"] for c in on_disk.claims("qoder-cn")], ["2026-12-27T12:40:16"])
        self.assertEqual(on_disk.clicks_since("qoder-cn", "2026-12-27T10:00:00")[0]["result"], "success")
        self.assertEqual(on_disk.tool_data("trae-cn")["balance"]["amount"], 1667)
        self.assertEqual(on_disk.tool_data("trae-cn")["balance"]["updated_at"], "2026-12-27T12:50:00")
        self.assertEqual(on_disk.reminder_marker("workbuddy", "claim"), "2026-12-27T00:00:00")

    def test_dashboard_hub_reports_claim_written_by_cli_hub(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dashboard = make_hub(tmp.name, now="2026-12-27T12:48:00")

        def claimed(snapshot, tool_id):
            return next(t for t in snapshot["tools"] if t["id"] == tool_id)["claimed"]

        self.assertFalse(claimed(dashboard.snapshot(), "qoder-cn"))
        make_hub(tmp.name, now="2026-12-27T12:40:16").store.add_claim("qoder-cn", "2026-12-27T12:40:16", "auto")
        after = dashboard.snapshot()
        self.assertTrue(claimed(after, "qoder-cn"))  # 无需重启看板即可看到命令行写入的领取记录

    def test_write_from_a_real_other_process_is_seen(self):
        self.dashboard.add_event("info", "seed", "看板先写入的事件", None, "2026-12-27T12:00:00")
        code = (
            "from pathlib import Path\n"
            "from app.store import Store\n"
            f"store = Store(Path({str(self.path)!r}))\n"
            "store.add_claim('workbuddy', '2026-12-27T12:40:11', 'auto')\n"
            "store.add_click('workbuddy', '2026-12-27T12:40:11', '2026-12-27T00:00:00', 'success')\n"
        )
        result = subprocess.run([sys.executable, "-c", code], cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.dashboard.claims("workbuddy"), [{"claimed_at": "2026-12-27T12:40:11", "source": "auto"}])
        self.assertEqual(len(self.dashboard.clicks_since("workbuddy", "2026-12-27T00:00:00")), 1)
        self.assertIn("看板先写入的事件", [e["message"] for e in self.dashboard.events()])  # 子进程没有覆盖父进程的写入

    def test_unchanged_file_is_not_reread_and_deleted_file_keeps_memory_data(self):
        self.dashboard.add_claim("workbuddy", "2026-12-27T12:40:11", "auto")
        reads = 0
        original = Store._read_raw

        def counting(store):
            nonlocal reads
            reads += 1
            return original(store)

        Store._read_raw = counting
        try:
            for _ in range(5):
                self.dashboard.claims("workbuddy")
        finally:
            Store._read_raw = original
        self.assertEqual(reads, 5)  # 内容未变：每次访问只读一次磁盘，不做多余解析
        self.path.unlink()  # 外部删除数据文件：保留内存数据，下次写入重建
        self.assertEqual(len(self.dashboard.claims("workbuddy")), 1)
        self.dashboard.add_claim("trae-cn", "2026-12-27T12:40:27", "auto")
        self.assertEqual(len(Store(self.path).claims("workbuddy")), 1)

    def test_corrupt_content_during_runtime_keeps_data_and_leaves_file_alone(self):
        self.dashboard.add_claim("workbuddy", "2026-12-27T12:40:11", "auto")
        self.path.write_text("{ not json", encoding="utf-8")  # 运行期间被外部写坏（或读到半截）
        self.assertEqual(len(self.dashboard.claims("workbuddy")), 1)  # 沿用内存数据
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{ not json")  # 不隔离、不改文件
        self.assertEqual(list(self.path.parent.glob("credits.json.corrupt-*")), [])
        self.cli.add_claim("trae-cn", "2026-12-27T12:40:27", "auto")  # 文件恢复为有效内容后继续同步
        self.assertEqual(len(self.dashboard.claims("trae-cn")), 1)


if __name__ == "__main__":
    unittest.main()
