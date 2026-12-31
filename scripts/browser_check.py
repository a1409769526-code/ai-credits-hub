#!/usr/bin/env python3
"""看板的真实浏览器检查（开发工具，不属于测试套件）：用本机 Chromium 无头执行看板页面的 JS。

做什么：
1. 用一套**虚构的示例数据**（见 ``demo_data``：假路径、假余额、固定文案）渲染看板页面；
2. 在页面末尾注入自检脚本：搜索 / 状态筛选 / 排序 / 空状态、三个附加面板、余额卡片、每秒刷新的倒计时，
   以及当前窗口宽度下是否有横向溢出、各网格的列数；
3. 调用 ``chromium --headless --dump-dom``（可用 ``--virtual-time-budget`` 推进定时器），取回自检结果。

不做什么：不启动客户端、不点击领取、不访问任何外部网站；读写的只有本脚本自己创建的临时目录。
示例数据里没有任何账号、邮箱、密钥或真实余额，截图可以放进 docs/screenshots/。

用法：
    python3 scripts/browser_check.py                 # 桌面宽度（1280）与窄屏宽度（390）各跑一次
    python3 scripts/browser_check.py --width 1024    # 只跑指定宽度
    python3 scripts/browser_check.py --json          # 机器可读输出
未安装 Chromium 时退出码 3 并说明原因。
"""
from __future__ import annotations

import argparse
import html as html_module
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.adapters import discover  # noqa: E402
from app.config import DEFAULTS, Config, deep_merge  # noqa: E402
from app.core import to_iso  # noqa: E402
from app.hub import Hub  # noqa: E402
from app.server import build_insights  # noqa: E402

discover()

CHROMIUM_CANDIDATES = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable")

HARNESS = r"""
(function () {
  var results = {checks: [], layout: {}};
  function check(name, ok, detail) { results.checks.push({name: name, ok: !!ok, detail: detail === undefined ? '' : String(detail)}); }
  function finish() {
    try {
      var grid = document.getElementById('tool-grid');
      var cols = function (el) { return el ? window.getComputedStyle(el).gridTemplateColumns.split(' ').length : 0; };
      results.layout = {
        innerWidth: window.innerWidth,
        scrollWidth: document.documentElement.scrollWidth,
        overflow: document.documentElement.scrollWidth > window.innerWidth,
        toolCols: cols(grid), balanceCols: cols(document.querySelector('.balances')), insightCols: cols(document.querySelector('.insights')),
        toolbarHeight: (document.querySelector('.toolbar') || {}).offsetHeight || 0
      };
    } catch (e) { results.layout = {error: String(e)}; }
    var doc = (window.parent && window.parent !== window) ? window.parent.document : document;  // 窄屏时页面跑在定宽 iframe 里，结果写回外层
    var pre = doc.createElement('pre'); pre.id = 'aich-test-results';
    pre.textContent = 'AICH-RESULTS' + JSON.stringify(results) + 'AICH-END';
    doc.body.appendChild(pre);
  }
  function run() {
    try {
      var all = function () { return Array.prototype.slice.call(document.querySelectorAll('#tool-grid .card')); };
      var visible = function () { return all().filter(function (c) { return !c.hidden; }); };
      var ids = function () { return visible().map(function (c) { return c.getAttribute('data-tool'); }); };
      var attr = function (name) { return visible().map(function (c) { return c.getAttribute(name); }); };
      var fire = function (el, type) { el.dispatchEvent(new Event(type, {bubbles: true})); };
      check('js-initialized', document.documentElement.classList.contains('js'));
      check('four-cards', all().length === 4, all().length);
      check('all-visible-initially', visible().length === 4, JSON.stringify(ids()));

      var q = document.getElementById('filter-q');
      q.value = 'trae'; fire(q, 'input');
      check('filter-search-id', JSON.stringify(ids()) === '["trae-cn"]', JSON.stringify(ids()));
      q.value = '国内版'; fire(q, 'input');
      check('filter-search-name', JSON.stringify(ids()) === '["qoder-cn","trae-cn"]', JSON.stringify(ids()));
      q.value = '不存在的工具'; fire(q, 'input');
      check('filter-empty-state', visible().length === 0 && document.getElementById('filter-empty').hidden === false);
      q.value = ''; fire(q, 'input');
      check('filter-empty-state-cleared', visible().length === 4 && document.getElementById('filter-empty').hidden === true);

      var st = document.getElementById('filter-state');
      st.value = 'claimed'; fire(st, 'change');
      var claimedTotal = all().filter(function (c) { return c.getAttribute('data-state') === 'claimed'; }).length;
      check('filter-state-claimed', claimedTotal >= 1 && visible().length === claimedTotal && visible().every(function (c) { return c.getAttribute('data-state') === 'claimed'; }), JSON.stringify(ids()));
      st.value = 'attention'; fire(st, 'change');
      check('filter-state-attention', visible().every(function (c) { return c.getAttribute('data-state') === 'attention'; }) && visible().length === 1, JSON.stringify(ids()));
      st.value = ''; fire(st, 'change');

      var so = document.getElementById('sort-tools');
      function ascending(name, cmp) { var v = attr(name); for (var i = 1; i < v.length; i++) { if (cmp(v[i - 1], v[i]) > 0) { return false; } } return true; }
      so.value = 'name'; fire(so, 'change');
      check('sort-name', ascending('data-name', function (a, b) { return a.localeCompare(b, 'zh'); }), JSON.stringify(attr('data-name')));
      so.value = 'expire'; fire(so, 'change');
      check('sort-expire', ascending('data-expire', function (a, b) { return Number(a) - Number(b); }), JSON.stringify(attr('data-expire')));
      so.value = 'state'; fire(so, 'change');
      check('sort-state', ascending('data-rank', function (a, b) { return Number(a) - Number(b); }), JSON.stringify(attr('data-rank')));
      so.value = ''; fire(so, 'change');
      check('sort-default', ascending('data-index', function (a, b) { return Number(a) - Number(b); }), JSON.stringify(attr('data-index')));
      so.value = 'name'; fire(so, 'change'); so.value = ''; fire(so, 'change');
      check('sort-restores-order', JSON.stringify(attr('data-index')) === '["0","1","2","3"]', JSON.stringify(attr('data-index')));

      check('panels-present', ['expiry', 'stats', 'plan', 'schedule', 'events'].every(function (id) { return !!document.getElementById(id); }));
      check('balance-cards', document.querySelectorAll('.balances .balance').length === 4);
      check('balance-unknown-shown', document.querySelectorAll('.balance.unknown').length === 1 && document.querySelector('.balance.unknown b').textContent === '未知');
      check('expiry-rows-tiers', document.querySelectorAll('#expiry tr.urgent').length === 1 && document.querySelectorAll('#expiry tr.soon').length === 1 && document.querySelectorAll('#expiry tr.notice').length === 1, document.querySelectorAll('#expiry tbody tr').length);
      check('expiry-reminded-state', /已提醒/.test(document.getElementById('expiry').textContent) && /未提醒/.test(document.getElementById('expiry').textContent));

      // 倒计时元素在页面加载时收集一次：改写两个现有元素的目标时刻，观察下一次 tick 是否按新目标刷新文案
      var spans = Array.prototype.slice.call(document.querySelectorAll('[data-countdown]'));
      var future = spans[0], past = spans[1];
      future.setAttribute('data-target', new Date(Date.now() + 125000).toISOString());
      past.setAttribute('data-target', new Date(Date.now() - 3600000).toISOString()); past.setAttribute('data-expired-text', '已到期');
      var tries = 0;
      (function poll() {
        tries += 1;
        if (/^还 2 分钟/.test(future.textContent) && past.textContent === '已到期') {
          check('countdown-tick', true, future.textContent + ' / ' + past.textContent);
          finish();
        } else if (tries > 40) {
          check('countdown-tick', false, future.textContent + ' / ' + past.textContent);
          finish();
        } else { setTimeout(poll, 250); }
      })();
    } catch (e) { check('exception', false, String(e && e.stack || e)); finish(); }
  }
  setTimeout(run, 200);
})();
"""


def find_chromium() -> str | None:
    for name in CHROMIUM_CANDIDATES:
        path = shutil.which(name)
        if path:
            return path
    return None


def demo_data(tmp: Path) -> tuple[Config, Hub]:
    """虚构的示例数据：三种到期分级、一个需处理、一个未录入余额、几条运行记录。时间相对当前时刻，不依赖固定日期。"""
    now = datetime.now().replace(microsecond=0, tzinfo=None)
    config_data = deep_merge(DEFAULTS, {
        "data_file": str(tmp / "credits.json"), "log_file": str(tmp / "app.log"),
        "server": {"port": 8766, "open_browser": False},
        "schedule": {"expiry_remind_hours": 200, "claim_at": "10:10"},
        "tools": {
            "workbuddy": {"launch_command": "/path/to/workbuddy", "expiry_days": 5},  # 约 5 天后到期：3 天以上（notice）
            "qoder-cn": {"launch_command": "/path/to/Qoder-CN/qoder-cn", "expiry_days": 2},
            "trae-cn": {"launch_command": "/path/to/trae-cn/trae-cn", "expiry_days": 1},
            "zcode": {"launch_command": "/path/to/zcode"},
        },
    })
    config = Config(config_data, tmp / "config.json", exists=True)
    config.validate()
    hub = Hub(config, browser=lambda url: False)
    hub.store.add_claim("workbuddy", to_iso(now - timedelta(hours=2)), source="auto")
    hub.store.add_claim("qoder-cn", to_iso(now - timedelta(hours=3)), source="auto")
    hub.store.add_claim("trae-cn", to_iso(now - timedelta(hours=5)), source="manual")
    hub.set_balance("workbuddy", 350)
    hub.set_balance("qoder-cn", 120)
    hub.set_balance("zcode", 100000000, unit="tokens")
    hub.store.set_attention("trae-cn", {"reason": "need_login", "code": "need_login", "category": "auth", "retryable": False, "message": "示例数据：需要登录后才能识别领取状态", "at": to_iso(now - timedelta(minutes=30))})
    hub.store.set_reminder_marker("qoder-cn", "expiry", hub.status("qoder-cn")["claimed_today_at"])  # Qoder 本轮到期提醒已发过
    for minutes, results in ((70, {"workbuddy": ("success", "ok"), "qoder-cn": ("success", "ok"), "trae-cn": ("need_login", "need_login")}),
                             (130, {"workbuddy": ("already_claimed", "already_claimed"), "qoder-cn": ("error", "rate_limited")})):
        hub.store.add_run({"at": to_iso(now - timedelta(minutes=minutes)), "tools": list(results), "results": {k: {"status": v[0], "code": v[1]} for k, v in results.items()}})
    return config, hub


def harness_page(hub: Hub) -> str:
    """渲染看板页面并在 </body> 前注入自检脚本（仅用于无头浏览器检查，不经过 HTTP，不含 CSP 头）。"""
    from app.page import render_page

    html = render_page(hub.snapshot(), "browser-check-token", build_insights(hub))
    return html.replace("</body>", f"<script>{HARNESS}</script></body>", 1)


def frame_page(inner_name: str, width: int, height: int = 2400) -> str:
    """外层页面：把看板放进定宽 iframe。无头 Chromium 的窗口最窄只有 500px，窄屏布局靠 iframe 宽度模拟。"""
    return f'<!doctype html><html><body style="margin:0"><iframe id="frame" src="{inner_name}" width="{width}" height="{height}" style="border:0"></iframe></body></html>'


def run_browser(chromium: str, html: str, width: int, height: int = 1400) -> dict:
    with tempfile.TemporaryDirectory(prefix="aich-browser-") as tmp:
        inner = Path(tmp) / "inner.html"
        inner.write_text(html, encoding="utf-8")
        outer = Path(tmp) / "index.html"
        outer.write_text(frame_page("inner.html", width), encoding="utf-8")
        window = max(width + 40, 600)
        cmd = [chromium, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", "--allow-file-access-from-files",
               f"--window-size={window},{height}", "--virtual-time-budget=20000", "--dump-dom", outer.as_uri()]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    match = re.search(r'<pre id="aich-test-results">(.*?)</pre>', proc.stdout, re.S)  # 取自检结果节点（脚本源码里也有标记字样，不能直接搜标记）
    if not match:
        raise RuntimeError(f"浏览器没有返回自检结果（退出码 {proc.returncode}）：{proc.stderr.strip()[:400]}")
    return json.loads(html_module.unescape(match.group(1))[len("AICH-RESULTS"):-len("AICH-END")])  # dump-dom 把文本节点里的引号转义成了实体


def take_screenshots(chromium: str, out_dir: Path) -> dict:
    """用真实 HTTP 服务（含 Content-Security-Policy 响应头）截图。只监听 127.0.0.1 的临时端口，拍完即停。"""
    import threading

    from app.server import DashboardServer

    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="aich-shots-") as tmp:
        _, hub = demo_data(Path(tmp))
        server = DashboardServer(hub, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            dom = subprocess.run([chromium, "--headless=new", "--no-sandbox", "--disable-gpu", "--dump-dom", server.url],
                                 capture_output=True, text=True, timeout=120).stdout
            js_ran = 'class="js"' in (re.search(r"<html[^>]*>", dom).group(0) if re.search(r"<html[^>]*>", dom) else "")
            files = []
            for name, width, height in (("dashboard-desktop-1280.png", 1280, 3300), ("dashboard-narrow-500.png", 500, 5600)):
                target = out_dir / name
                subprocess.run([chromium, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", f"--window-size={width},{height}",
                                "--virtual-time-budget=4000", f"--screenshot={target}", server.url], capture_output=True, text=True, timeout=120)
                files.append(str(target) if target.exists() else f"{target}（未生成）")
        finally:
            server.httpd.shutdown()
            server.httpd.server_close()
    return {"ok": js_ran, "files": files}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--width", type=int, action="append", help="只跑指定宽度（可重复；默认 1280 与 390）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--shots", default=None, metavar="DIR", help="另外用真实 HTTP 服务（带 CSP 头）截图保存到 DIR：桌面 1280px 与窄屏 500px 各一张")
    args = parser.parse_args(argv)
    chromium = find_chromium()
    if not chromium:
        print("未找到 Chromium / Chrome，无法做真实浏览器检查（可安装 chromium 后重试）。", file=sys.stderr)
        return 3
    widths = args.width or [1280, 390]
    report = {"chromium": chromium, "runs": []}
    failed = 0
    with tempfile.TemporaryDirectory(prefix="aich-demo-") as tmp:
        _, hub = demo_data(Path(tmp))
        html = harness_page(hub)
        for width in widths:
            result = run_browser(chromium, html, width)
            result["width"] = width
            bad = [c for c in result["checks"] if not c["ok"]]
            failed += len(bad) + (1 if result.get("layout", {}).get("overflow") else 0)
            report["runs"].append(result)
            if not args.json:
                print(f"宽度 {width}px：{len(result['checks']) - len(bad)}/{len(result['checks'])} 项通过；布局 {json.dumps(result['layout'], ensure_ascii=False)}")
                for check in bad:
                    print(f"  ✗ {check['name']}：{check['detail'][:200]}")
    if args.shots:
        report["http"] = take_screenshots(chromium, Path(args.shots))
        failed += 0 if report["http"].get("ok") else 1
        if not args.json:
            print(f"真实 HTTP 服务：JS 在 CSP 下{'已' if report['http'].get('ok') else '未'}执行；截图 {report['http'].get('files')}")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif failed:
        print(f"共 {failed} 项未通过。")
    else:
        print("全部通过。")
    return 1 if failed else 0


if __name__ == "__main__":
    os.environ.setdefault("AICH_LOG_FILE", os.devnull)  # 自检不写项目日志
    raise SystemExit(main())
