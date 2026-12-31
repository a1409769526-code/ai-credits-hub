"""看板附加面板（临期 / 统计 / 调度计划）、筛选排序工具栏与无障碍属性：服务端渲染 + 只读接口，不触发领取。"""
from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from .helpers import discover, freeze_clock, make_hub
except ImportError:  # pragma: no cover
    from helpers import discover, freeze_clock, make_hub

discover()

from app.page import JS, render_page  # noqa: E402
from app.server import build_insights, handle_get  # noqa: E402

NOW = "2026-12-22T12:00:00"


class InsightsPageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def hub(self, **overrides):
        return make_hub(self.tmp.name, now=NOW, **overrides)

    def page(self, hub, insights=None):
        return render_page(hub.snapshot(), "tok", build_insights(hub) if insights is None else insights)

    def test_insights_endpoint_and_panels(self):
        hub = self.hub(tools={"trae-cn": {"expiry_days": 7, "expiry_remind_hours": 200}})
        hub.store.add_claim("trae-cn", "2026-12-22T10:08:00")
        hub.store.add_run({"at": "2026-12-22T10:06:00", "tools": ["trae-cn"], "results": {"trae-cn": {"status": "success", "code": "ok"}}})
        response = handle_get(hub, "/api/insights")
        self.assertEqual(response.status, 200)
        data = json.loads(response.body)
        self.assertEqual(sorted(data), ["expiry", "ok", "plan", "stats"])
        self.assertEqual([i["tool_id"] for i in data["expiry"]["items"]], ["trae-cn"])
        self.assertEqual(data["stats"]["summary"]["success_rate"], 1.0)
        self.assertEqual(data["plan"]["next_run_at"], "2026-12-22T12:00:00")  # 其余每日型工具已到点未领
        page = self.page(hub)
        for needle in ('id="expiry"', "临期清单", "还 6 天 22 小时", 'id="stats"', "成功率 100.0%", 'id="plan"', "领取调度计划",
                       'class="card claimed expiring" data-tool="trae-cn"', '<span class="tag soon">临期</span>'):
            self.assertIn(needle, page)
        self.assertEqual(re.search(r'<article class="([^"]*)" data-tool="workbuddy"', page).group(1), "card unclaimed")  # 没有到期时间的工具不高亮
        self.assertNotIn('<span class="tag', page.split('data-tool="workbuddy"')[1].split("</article>")[0])

    def test_empty_expired_busy_and_error_states(self):
        page = self.page(self.hub())  # 没有任何领取 / 运行记录
        self.assertIn("没有在阈值内到期的积分。", page)
        self.assertIn("暂无自动领取运行记录", page)
        self.assertIn("暂无记录", page)
        self.assertIn("失败原因：无", page)
        self.assertNotIn('class="tag', page)
        os.makedirs(os.path.join(self.tmp.name, "expired"), exist_ok=True)  # 独立的数据目录，避免沿用上面的记录
        hub = make_hub(os.path.join(self.tmp.name, "expired"), now=NOW, tools={"trae-cn": {"expiry_days": 7}})
        hub.store.add_claim("trae-cn", "2026-12-10T10:08:00")
        page = self.page(hub)
        self.assertIn('<span class="tag expired">已到期</span>', page)
        self.assertIn("<td>已到期</td>", page)
        hub = self.hub()
        hub.config.data_file.parent.mkdir(parents=True, exist_ok=True)
        from app.hub import ClaimLock
        with ClaimLock(hub.config.data_file.parent / "claim.lock"):
            page = self.page(hub)
        self.assertIn("另一个领取进程正在运行", page)
        page = self.page(hub, {"ok": False, "error": "ValueError: <boom>"})
        self.assertIn("读取失败：ValueError: &lt;boom&gt;", page)  # 错误状态可见且已转义
        self.assertNotIn('id="plan"', page)
        with mock.patch("app.server.build_insights", side_effect=RuntimeError("disk <gone>")):
            response = handle_get(hub, "/api/insights")
        self.assertEqual((response.status, json.loads(response.body)["error"]["code"]), (500, "insights_failed"))
        self.assertIn("disk <gone>", response.body.decode())  # JSON 接口原样返回错误消息（不含敏感信息时）
        self.assertEqual(handle_get(hub, "/").status, 200)  # 页面本身不因附加面板出错而 500

    def test_disabled_tools_render_empty_plan(self):
        page = self.page(self.hub(tools={t: {"enabled": False} for t in ("workbuddy", "qoder-cn", "trae-cn", "zcode")}))
        self.assertIn("没有启用的工具。", page)
        self.assertIn("下次运行：--", page)
        self.assertNotIn("<article", page)

    def test_toolbar_and_accessibility(self):
        page = self.page(self.hub())
        self.assertIn('<a class="skip" href="#tools">跳到工具列表</a>', page)
        self.assertIn('<main id="tools" tabindex="-1">', page)
        self.assertIn('id="filter-q"', page)
        self.assertIn('<label for="filter-q">搜索</label>', page)
        self.assertIn('<label for="filter-state">状态</label>', page)
        self.assertIn('<label for="sort-tools">排序</label>', page)
        self.assertIn('id="filter-empty" role="status" hidden>没有匹配的工具。</p>', page)
        self.assertIn("<noscript>", page)
        self.assertIn('aria-label="输入 WorkBuddy 的余额"', page)
        self.assertEqual(page.count("<th>"), 0)  # 所有表头都带 scope
        self.assertGreaterEqual(page.count('<th scope="col">'), 20)
        for name in ("schedule", "events", "expiry", "stats", "plan"):
            self.assertRegex(page, rf'<section class="panel[^"]*" id="{name}" aria-labelledby="{name}-title"><h2 id="{name}-title">')
        self.assertIn(":focus-visible{outline:2px solid var(--accent)", page)
        self.assertIn("[hidden]{display:none!important}", page)
        self.assertNotIn(".badge.closed{background:var(--line);color:var(--muted)}", page)  # 对比度：改用正文色
        self.assertEqual(page.count('data-state="'), 4)
        for needle in ("function applyFilters()", "addEventListener('input', applyFilters)", "addEventListener('change', applyFilters)", "empty.hidden = shown > 0", "card.hidden = !hit"):
            self.assertIn(needle, JS)


class BalanceAndExpiryUiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def hub(self, **overrides):
        return make_hub(self.tmp.name, now=NOW, **overrides)

    def test_balance_cards_show_unit_source_and_unverified_or_unknown(self):
        hub = self.hub()
        hub.set_balance("workbuddy", 350)
        hub.set_balance("zcode", 1000, unit="tokens")
        page = render_page(hub.snapshot(), "tok")
        strip = page.split('<section class="balances" aria-label="各平台余额">')[1].split("</section>")[0]
        self.assertIn('<div class="balance" data-balance-card="workbuddy"><span class="chip">WorkBuddy</span><b>350 积分</b><small>手动录入 · 未核验（以客户端为准）', strip)
        self.assertIn('<b>1000 tokens</b><small>手动录入 · 未核验', strip)  # 单位按录入 / 适配器声明
        self.assertEqual(strip.count('<div class="balance unknown"'), 2)  # Qoder / Trae 未录入 → 未知，不伪造
        self.assertIn('<b>未知</b><small>未录入余额</small>', strip)
        self.assertIn('<span class="tag unverified">未核验</span><small>手动录入 · 更新于', page)  # 工具卡片里同样标注
        status = hub.status("workbuddy")
        self.assertEqual((status["balance_source"], status["balance_unit"], status["balance_verified"]), ("manual", "积分", False))
        # 手动来源即使传 verified=True 也不算核验
        hub.set_balance("qoder-cn", 5, verified=True)
        self.assertFalse(hub.status("qoder-cn")["balance_verified"])
        self.assertNotIn("已核验", render_page(hub.snapshot(), "tok"))

    def test_expiry_tiers_countdown_and_reminder_state(self):
        from app.hub import expiry_tier
        hub = self.hub(
            tools={
                "workbuddy": {"expiry_days": 7},  # 到期 12-29：notice
                "trae-cn": {"expiry_days": 2, "expiry_remind_hours": 200},  # 到期 12-24 12:00：soon（≤72h）
                "qoder-cn": {"expiry_days": 1, "expiry_remind_hours": 200},  # 到期 12-23 12:00：urgent（≤24h）
            },
            schedule={"expiry_remind_hours": 200},
        )
        for tool_id, at in (("workbuddy", "2026-12-22T10:00:00"), ("trae-cn", "2026-12-22T11:00:00"), ("qoder-cn", "2026-12-22T11:30:00")):
            hub.store.add_claim(tool_id, at)
        listing = hub.expiry_list()
        self.assertEqual([(i["tool_id"], i["tier"], i["tier_label"]) for i in listing["items"]], [
            ("qoder-cn", "urgent", "24 小时内到期"), ("trae-cn", "soon", "3 天内到期"), ("workbuddy", "notice", "3 天以上")
        ])  # 按到期时间从近到远
        self.assertTrue(all(i["reminded"] is False for i in listing["items"]))
        self.assertEqual([expiry_tier(s) for s in (-1, 0, 3600, 86400, 86401, 3 * 86400, 3 * 86400 + 1)], ["expired", "expired", "urgent", "urgent", "soon", "soon", "notice"])
        hub.store.set_reminder_marker("qoder-cn", "expiry", hub.status("qoder-cn")["claimed_today_at"])  # 本轮的到期提醒已发过
        hub.store.set_reminder_marker("trae-cn", "expiry", "2026-12-21T11:00:00")  # 上一轮的标记：本轮还没提醒
        listing = hub.expiry_list()
        self.assertEqual({i["tool_id"]: i["reminded"] for i in listing["items"]}, {"qoder-cn": True, "trae-cn": False, "workbuddy": False})
        page = render_page(hub.snapshot(), "tok", build_insights(hub))
        table = page.split('id="expiry"')[1].split("</table>")[0]
        self.assertIn('<tr class="urgent"><td>Qoder 国内版</td><td>2026-12-23 11:30</td><td><span data-countdown data-target="2026-12-23T11:30:00" data-expired-text="已到期">还 23 小时 30 分</span></td><td>24 小时内到期</td><td>已提醒</td>', table)
        self.assertIn('<tr class="soon"><td>Trae 国内版</td>', table)
        self.assertIn("<td>3 天内到期</td><td>未提醒</td>", table)
        self.assertIn("剩余时间每秒刷新", table)
        self.assertIn("setInterval(tick, 1000)", page)
        self.assertIn("el.getAttribute('data-expired-text') || '即将刷新'", page)
        os.makedirs(os.path.join(self.tmp.name, "expired"), exist_ok=True)  # 独立的数据目录，避免沿用上面的记录
        hub = make_hub(os.path.join(self.tmp.name, "expired"), now=NOW, tools={"trae-cn": {"expiry_days": 7}})
        hub.store.add_claim("trae-cn", "2026-12-10T10:08:00")
        item = hub.expiry_list()["items"][0]
        self.assertEqual((item["tier"], item["reminded"]), ("expired", False))
        self.assertIn('<tr class="expired"><td>Trae 国内版</td><td>2026-12-17 10:08</td><td><span data-countdown data-target="2026-12-17T10:08:00" data-expired-text="已到期">已到期</span></td>', render_page(hub.snapshot(), "tok", build_insights(hub)))


class PageCliSmokeTests(unittest.TestCase):
    def test_real_server_route_registers_insights(self):
        from app.cli import main  # noqa: F401  仅确认导入链正常；真实 HTTP 往返由 test_server 覆盖
        self.assertTrue(callable(main))


if __name__ == "__main__":
    unittest.main()
