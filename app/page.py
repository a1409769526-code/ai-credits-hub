"""看板页面：服务端渲染 HTML（标准库，无前端依赖），少量原生 JS 负责操作与倒计时。"""
from __future__ import annotations

import html
import sys
from typing import Any

from . import APP_NAME, APP_NAME_EN
from .core import fmt_dt, humanize_delta, parse_iso

STATE_LABEL = {"claimed": "已领 ✓", "unclaimed": "可领取", "attention": "需处理", "closed": "未开放"}
SOURCE_LABEL = {"web": "网页标记", "cli": "命令行标记", "auto": "自动领取"}
BALANCE_SOURCE_LABEL = {"manual": "手动录入", "web": "网页录入", "cli": "命令行录入", "auto": "自动读取"}

CSS = """
:root{--bg:#f4f6fa;--card:#fff;--text:#1d2433;--muted:#667085;--line:#e4e7ec;--ok:#12805c;--ok-bg:#e7f6ef;
--warn:#b54708;--warn-bg:#fff4e5;--bad:#b42318;--bad-bg:#feeceb;--accent:#3554d1;--accent-bg:#e8edff;--btn-text:#fff}
@media (prefers-color-scheme: dark){:root{--bg:#0f1218;--card:#181d26;--text:#e6e9ef;--muted:#98a2b3;--line:#2a3140;
--ok:#4ade80;--ok-bg:#11301f;--warn:#fbbf24;--warn-bg:#3a2a0b;--bad:#f87171;--bad-bg:#3b1414;--accent:#8da2ff;
--accent-bg:#1d2540;--btn-text:#0f1218}}
*{box-sizing:border-box}
body{margin:0;font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif;color:var(--text);background:var(--bg)}
.topbar{display:flex;justify-content:space-between;align-items:center;padding:16px 24px;border-bottom:1px solid var(--line);background:var(--card)}
.topbar h1{margin:0;font-size:20px}
.sub{color:var(--muted);margin-left:8px;font-size:13px;font-weight:400}
.clock{color:var(--muted);font-variant-numeric:tabular-nums}
.wrap{max-width:1240px;margin:0 auto;padding:20px 24px 48px}
.summary{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:20px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 16px}
.stat b{display:block;font-size:24px}
.stat span{color:var(--muted);font-size:13px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(360px,1fr));gap:16px;margin-bottom:20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px;display:flex;flex-direction:column;gap:12px}
.card.attention{border-color:var(--bad)}
.card-head{display:flex;justify-content:space-between;align-items:flex-start;gap:8px}
.card-head h2{margin:0;font-size:17px}
.chip{color:var(--muted);font-size:12px;font-family:ui-monospace,Menlo,Consolas,monospace}
.badge{padding:3px 10px;border-radius:999px;font-size:13px;font-weight:600;white-space:nowrap}
.badge.claimed{background:var(--ok-bg);color:var(--ok)}
.badge.unclaimed{background:var(--warn-bg);color:var(--warn)}
.badge.attention{background:var(--bad-bg);color:var(--bad)}
.badge.closed{background:var(--line);color:var(--text)}
.kv{display:grid;grid-template-columns:76px 1fr;gap:6px 12px;margin:0}
.kv dt{color:var(--muted)}
.kv dd{margin:0}
small{color:var(--muted)}
.steps h3{margin:0 0 4px;font-size:13px;color:var(--muted)}
.steps ol{margin:0;padding-left:20px}
.steps li{margin:2px 0}
.actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:auto}
button{font:inherit;border:1px solid var(--line);background:var(--card);color:var(--text);border-radius:8px;padding:7px 12px;cursor:pointer}
button.primary{background:var(--accent);border-color:var(--accent);color:var(--btn-text)}
button:disabled{opacity:.6;cursor:default}
form.inline{display:inline-flex;gap:6px;margin-top:4px}
input{font:inherit;padding:5px 8px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--text);width:130px}
.alert{padding:10px 12px;border-radius:10px;background:var(--bad-bg);color:var(--bad)}
.notice{padding:10px 12px;border-radius:10px;background:var(--accent-bg);color:var(--accent);margin-bottom:16px}
.hint{color:var(--muted);font-size:13px;flex-basis:100%}
.panel{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px;margin-bottom:16px}
.panel h2{margin:0 0 8px;font-size:16px}
.panel table{width:100%;border-collapse:collapse;font-size:14px}
.panel td,.panel th{text-align:left;padding:4px 8px;border-bottom:1px solid var(--line);vertical-align:top}
.panel ul{margin:6px 0 0;padding-left:18px;color:var(--muted);font-size:13px}
.lvl{white-space:nowrap;font-size:12px}
.lvl.warning{color:var(--warn)}
.lvl.info{color:var(--ok)}
footer{color:var(--muted);font-size:13px;word-break:break-all}
#toast{position:fixed;right:20px;bottom:20px;max-width:440px;padding:10px 14px;border-radius:10px;background:var(--text);color:var(--bg);opacity:0;transition:opacity .2s;pointer-events:none}
#toast.show{opacity:1}
[hidden]{display:none!important}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.skip{position:absolute;left:-999px;top:0;background:var(--card);color:var(--accent);padding:8px 12px;z-index:2;border-radius:0 0 8px 0}
.skip:focus{left:0}
#tools:focus{outline:none}
.toolbar{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;margin-bottom:16px}
.toolbar select{font:inherit;padding:5px 8px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--text)}
.toolbar input{width:200px}
.card.expiring{border-color:var(--warn)}
.tag{padding:1px 8px;border-radius:999px;font-size:12px;font-weight:600;margin-left:6px;white-space:nowrap}
.tag.soon{background:var(--warn-bg);color:var(--warn)}
.tag.expired{background:var(--bad-bg);color:var(--bad)}
.panel-note{margin:0 0 8px;color:var(--muted);font-size:13px}
.panel tr.soon td:nth-child(3){color:var(--warn);font-weight:600}
.panel tr.expired td:nth-child(3){color:var(--bad);font-weight:600}
.insights{display:grid;grid-template-columns:repeat(auto-fit,minmax(360px,1fr));gap:16px}
.balances{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin-bottom:20px}
.balance{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 16px}
.balance b{display:block;font-size:22px}
.balance.unknown b{color:var(--muted);font-size:17px;font-weight:500}
.balance small{display:block;margin-top:2px}
.tag.unverified{background:var(--line);color:var(--text);font-weight:500}
.panel tr.urgent td:nth-child(3){color:var(--bad);font-weight:600}
.panel tr.notice td:nth-child(3){color:var(--muted)}
.insights .panel{margin-bottom:0}
"""

JS = """
(function () {
  document.documentElement.classList.add('js');  // 标记脚本已执行（渐进增强；<noscript> 时不会出现）
  var meta = document.querySelector('meta[name="aich-token"]');
  var token = meta ? meta.getAttribute('content') : '';
  var toastEl = document.getElementById('toast');
  var toastTimer = null;
  function toast(msg) {
    if (!toastEl) return;
    toastEl.textContent = msg;
    toastEl.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toastEl.classList.remove('show'); }, 6000);
  }
  function post(path, payload) {
    return fetch(path, {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-AICH-Token': token},
      body: JSON.stringify(payload || {})
    }).then(function (r) { return r.json().catch(function () { return {}; }); });
  }
  function fail(data) { toast((data && data.error && data.error.message) || (data && data.message) || '操作失败'); }
  document.addEventListener('click', function (ev) {
    var btn = ev.target.closest('button[data-open],button[data-claim],button[data-unclaim],button[data-attention-clear]');
    if (!btn) return;
    var id, path, payload;
    if (btn.dataset.open !== undefined) { id = btn.dataset.open; path = '/api/open'; }
    else if (btn.dataset.claim !== undefined) { id = btn.dataset.claim; path = '/api/claim'; }
    else if (btn.dataset.unclaim !== undefined) { id = btn.dataset.unclaim; path = '/api/claim'; }
    else { id = btn.dataset.attentionClear; path = '/api/attention/clear'; }
    payload = {tool_id: id, claimed: btn.dataset.unclaim === undefined};
    btn.disabled = true;
    post(path, payload).then(function (data) {
      if (path === '/api/open') {
        btn.disabled = false;
        toast(data.message || (data.ok ? '已打开' : '未能打开'));
      } else if (data.ok) {
        location.reload();
      } else {
        btn.disabled = false;
        fail(data);
      }
    }).catch(function (err) { btn.disabled = false; toast('请求失败：' + err); });
  });
  document.addEventListener('submit', function (ev) {
    var form = ev.target.closest('form[data-balance]');
    if (!form) return;
    ev.preventDefault();
    post('/api/balance', {tool_id: form.getAttribute('data-balance'), amount: form.elements.amount.value})
      .then(function (data) { if (data.ok) { location.reload(); } else { fail(data); } })
      .catch(function (err) { toast('请求失败：' + err); });
  });
  var grid = document.getElementById('tool-grid');
  if (grid) {
    var q = document.getElementById('filter-q');
    var stateSel = document.getElementById('filter-state');
    var sortSel = document.getElementById('sort-tools');
    var empty = document.getElementById('filter-empty');
    function applyFilters() {
      var needle = (q.value || '').trim().toLowerCase();
      var state = stateSel.value;
      var cards = Array.prototype.slice.call(grid.querySelectorAll('.card'));
      var shown = 0;
      cards.forEach(function (card) {
        var hit = (!needle || card.getAttribute('data-name').toLowerCase().indexOf(needle) >= 0
          || card.getAttribute('data-tool').indexOf(needle) >= 0) && (!state || card.getAttribute('data-state') === state);
        card.hidden = !hit;
        if (hit) shown += 1;
      });
      empty.hidden = shown > 0;
      var mode = sortSel.value;
      cards.sort(function (a, b) {
        if (mode === 'name') return a.getAttribute('data-name').localeCompare(b.getAttribute('data-name'), 'zh');
        if (mode === 'expire') return Number(a.getAttribute('data-expire')) - Number(b.getAttribute('data-expire'));
        if (mode === 'state') return Number(a.getAttribute('data-rank')) - Number(b.getAttribute('data-rank'));
        return Number(a.getAttribute('data-index')) - Number(b.getAttribute('data-index'));
      });
      cards.forEach(function (card) { grid.appendChild(card); });
    }
    q.addEventListener('input', applyFilters);
    stateSel.addEventListener('change', applyFilters);
    sortSel.addEventListener('change', applyFilters);
  }
  function humanize(ms) {
    var s = Math.floor(ms / 1000);
    if (s <= 0) return '即将刷新';
    var d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
    if (d) return d + ' 天 ' + h + ' 小时';
    if (h) return h + ' 小时 ' + m + ' 分';
    if (m) return m + ' 分钟';
    return '不到 1 分钟';
  }
  var counters = Array.prototype.slice.call(document.querySelectorAll('[data-countdown]'));
  function tick() {
    var now = Date.now();
    counters.forEach(function (el) {
      var target = new Date(el.getAttribute('data-target')).getTime();
      if (isNaN(target)) return;
      var left = target - now;
      // 已过目标时刻：各处用自己的文案（刷新 → 即将刷新；到期 → 已到期）
      el.textContent = left <= 0 ? (el.getAttribute('data-expired-text') || '即将刷新') : '还 ' + humanize(left);
    });
  }
  tick();
  setInterval(tick, 1000);
  var boundary = document.body.getAttribute('data-next-boundary');
  if (boundary) {
    var at = new Date(boundary).getTime() - Date.now() + 2000;
    setTimeout(function () { location.reload(); }, Math.max(1000, at));
  }
})();
"""


def _e(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _fmt_amount(value: Any) -> str:
    if value is None:
        return "--"
    return f"{value:g}" if isinstance(value, float) else str(value)


def _rel(now, target_iso: str) -> str:
    return "还 " + humanize_delta((parse_iso(target_iso) - now).total_seconds())


def _countdown(target_iso: str, now) -> str:
    return f'<span data-countdown data-target="{_e(target_iso)}">{_e(_rel(now, target_iso))}</span>'


def _balance_source(tool: dict[str, Any]) -> str:
    return BALANCE_SOURCE_LABEL.get(tool.get("balance_source") or "manual", tool.get("balance_source") or "手动录入")


def _balance_text(tool: dict[str, Any]) -> str:
    """卡片里的余额：数值 + 单位 + 来源；没有数据时如实显示“未知”。手动录入的值工具从未核验，一律带「未核验」。"""
    e = _e
    if tool["balance"] is None:
        return "未知（未录入；工具不会自动读取余额）"
    updated = f' · 更新于 {e(fmt_dt(tool["balance_updated_at"]))}' if tool["balance_updated_at"] else ""
    verified = '<span class="tag ok">已核验</span>' if tool.get("balance_verified") else '<span class="tag unverified">未核验</span>'
    return f"{e(_fmt_amount(tool['balance']))} {e(tool.get('balance_unit') or '积分')} {verified}<small>{e(_balance_source(tool))}{updated}</small>"


def _balance_strip(tools: list[dict[str, Any]]) -> str:
    """各平台余额卡片（工具卡片上方）：余额、单位、更新时间、来源 / 未核验；无数据如实显示“未知”。"""
    e = _e
    cards = []
    for tool in tools:
        unknown = tool["balance"] is None
        if unknown:
            value, note = "未知", "未录入余额"
        else:
            value = f"{e(_fmt_amount(tool['balance']))} {e(tool.get('balance_unit') or '积分')}"
            note = e(_balance_source(tool)) + (" · 已核验" if tool.get("balance_verified") else " · 未核验（以客户端为准）")
            if tool["balance_updated_at"]:
                note += f" · {e(fmt_dt(tool['balance_updated_at']))}"
        cards.append(
            f'<div class="balance{" unknown" if unknown else ""}" data-balance-card="{e(tool["id"])}">'
            f'<span class="chip">{e(tool["name"])}</span><b>{value}</b><small>{note}</small></div>'
        )
    return '<section class="balances" aria-label="各平台余额">' + "".join(cards) + "</section>" if cards else ""


def _platform_hint(hints: dict[str, str]) -> str:
    key = {"darwin": "darwin", "win32": "win32"}.get(sys.platform, "linux")
    return hints.get(key) or hints.get("darwin") or ""


STATE_RANK = {"attention": 0, "unclaimed": 1, "closed": 2, "claimed": 3}
TOOLBAR = (
    '<section class="panel toolbar" aria-label="筛选与排序工具">'
    '<label for="filter-q">搜索</label>'
    '<input type="search" id="filter-q" placeholder="工具名或 ID" autocomplete="off">'
    '<label for="filter-state">状态</label>'
    '<select id="filter-state"><option value="">全部</option><option value="attention">需处理</option>'
    '<option value="unclaimed">可领取</option><option value="closed">未开放</option><option value="claimed">已领</option></select>'
    '<label for="sort-tools">排序</label>'
    '<select id="sort-tools"><option value="">默认顺序</option><option value="state">按状态</option>'
    '<option value="name">按名称</option><option value="expire">按到期时间</option></select>'
    '<noscript><span class="hint">筛选与排序需要启用 JavaScript；不启用时全部工具按默认顺序显示。</span></noscript>'
    "</section>"
)


def _card(tool: dict[str, Any], now, index: int = 0, expiry_state: str | None = None) -> str:
    e = _e
    batch = tool.get("period_kind") == "batch"
    # 批次型活动（如 ZCode Weekend Build）不在可领取时段时显示“未开放”，而不是“可领取”
    closed = (not tool["claimed"]) and tool.get("window_open") is False
    state = "attention" if tool["attention"] else ("claimed" if tool["claimed"] else ("closed" if closed else "unclaimed"))
    refresh_label = tool["effective_refresh_time"] + ("" if tool["refresh_time_known"] else "（默认）")
    next_claim = "现在可领" if (not tool["claimed"] and not closed) else fmt_dt(tool["next_claim_at"])
    if tool["expires_at"]:
        expires = f"{fmt_dt(tool['expires_at'])}（{_countdown(tool['expires_at'], now)}）"
        if expiry_state == "expired":
            expires += '<span class="tag expired">已到期</span>'
        elif expiry_state == "soon":
            expires += '<span class="tag soon">临期</span>'
    else:
        expires = "未知（可在 config.json 设置 expiry_days）"
    balance = _balance_text(tool)
    balance += (
        f'<form class="inline" data-balance="{e(tool["id"])}">'
        f'<input name="amount" type="text" inputmode="decimal" placeholder="输入余额" aria-label="输入 {e(tool["name"])} 的余额" required>'
        "<button type=\"submit\">更新余额</button></form>"
    )
    if tool["claimed"]:
        source = SOURCE_LABEL.get(tool["claimed_source"] or "", tool["claimed_source"] or "")
        claim_line = f'<dd>{e(fmt_dt(tool["claimed_today_at"]))} <small>{e(source)}</small></dd>'
        claim_button = f'<button data-unclaim="{e(tool["id"])}">撤销标记</button>'
    else:
        claim_button = f'<button class="primary" data-claim="{e(tool["id"])}">标记已领</button>'
        claim_line = ""
    claimed_row = f"<dt>领取时间</dt>{claim_line}" if tool["claimed"] else ""
    alert = ""
    if tool["attention"]:
        alert = (
            f'<div class="alert">⚠ 需要手动处理：{e(tool["attention"].get("message", ""))}<br>'
            f'<small>本工具不会尝试绕过登录或验证码，也不会自动重试。请在客户端中手动处理后，再标记已领。</small> '
            f'<button data-attention-clear="{e(tool["id"])}">我已处理</button></div>'
        )
    hint = ""
    if not tool["launch_configured"]:
        example = _platform_hint(tool.get("launch_hints") or {})
        hint = (
            f'<span class="hint">未配置启动命令：在 config.json 的 tools."{e(tool["id"])}".launch_command 填写。'
            + (f"示例：{e(example)}" if example else "")
            + "</span>"
        )
    steps = "".join(f"<li>{e(step)}</li>" for step in tool["claim_steps"])
    if batch:
        amount = f"<dt>额度</dt><dd>{e(tool.get('amount_label') or _fmt_amount(tool['daily_amount']))}</dd>"
        refresh = f"<dt>下次批次</dt><dd>{_countdown(tool['next_refresh_at'], now)}</dd>"
    else:
        amount = f"<dt>每日积分</dt><dd>+{e(_fmt_amount(tool['daily_amount']))} / 天</dd>"
        refresh = f"<dt>刷新时间</dt><dd>{e(refresh_label)}<br><small>下次刷新 {_countdown(tool['next_refresh_at'], now)}</small></dd>"
    seconds = tool.get("seconds_to_expire")
    return (
        f'<article class="card {state}{" expiring" if expiry_state else ""}" data-tool="{e(tool["id"])}" '
        f'data-name="{e(tool["name"])}" data-state="{state}" data-rank="{STATE_RANK[state]}" data-index="{index}" '
        f'data-expire="{seconds if seconds is not None else 10 ** 15}">'
        f'<div class="card-head"><div><h2>{e(tool["name"])}</h2><span class="chip">{e(tool["id"])}</span></div>'
        f'<span class="badge {state}">{STATE_LABEL[state]}</span></div>'
        f'<dl class="kv">'
        f"{amount}"
        f"{refresh}"
        f"<dt>下次可领</dt><dd>{e(next_claim)}</dd>"
        f"<dt>到期</dt><dd>{expires}</dd>"
        f"<dt>余额</dt><dd>{balance}</dd>"
        f"{claimed_row}</dl>"
        f"{alert}"
        f'<div class="steps"><h3>领取入口</h3><ol>{steps}</ol></div>'
        f'<div class="actions"><button class="primary" data-open="{e(tool["id"])}">打开客户端</button>{claim_button}{hint}</div>'
        "</article>"
    )


def _schedule_panel(schedule: dict[str, Any]) -> str:
    e = _e
    rows = []
    for item in schedule.get("items", []):
        if item["claimed"]:
            state = "本轮已领 → 跳过本轮提醒"
        elif item.get("window_open") is False:
            state = "未开放 → 批次开始时提醒"
        else:
            state = "待领取 → 到点提醒"
        rows.append(
            f"<tr><td>{e(item['name'])}</td><td>{e(item['remind_at'] or '--')}</td>"
            f"<td>{e(fmt_dt(item['next_reminder_at']))}</td><td>{e(state)}</td></tr>"
        )
    enabled = "已启用" if schedule.get("enabled") else "未启用"
    notify = "已配置" if schedule.get("notify_command_configured") else "未配置"
    return (
        '<section class="panel" id="schedule" aria-labelledby="schedule-title"><h2 id="schedule-title">调度与提醒（' + enabled + "）</h2>"
        "<table><thead><tr><th scope=\"col\">工具</th><th scope=\"col\">提醒时间</th><th scope=\"col\">下次提醒</th><th scope=\"col\">本轮</th></tr></thead><tbody>"
        + "".join(rows) + "</tbody></table>"
        "<ul><li>到点只做提醒：记录事件 + 写日志，并按配置打开看板 / 客户端 / 桌面通知；"
        f"打开客户端：{'是' if schedule.get('open_clients') else '否'}，桌面通知命令：{notify}。</li>"
        "<li>不会自动登录、不会自动领取、不会绕过验证码；提醒时间在 config.json 的 schedule 中修改。</li></ul></section>"
    )


def _events_panel(events: list[dict[str, Any]]) -> str:
    e = _e
    rows = []
    for event in events:
        level = "提醒" if event.get("level") == "warning" else "记录"
        rows.append(
            f'<tr><td class="lvl {e(event.get("level", "info"))}">{e(fmt_dt(event.get("at")))}</td>'
            f'<td>{e(level)}</td><td>{e(event.get("message", ""))}</td></tr>'
        )
    body = "".join(rows) if rows else "<tr><td colspan=\"3\">暂无事件</td></tr>"
    return (
        '<section class="panel" id="events" aria-labelledby="events-title"><h2 id="events-title">最近事件</h2>'
        '<table><thead><tr><th scope="col">时间</th><th scope="col">级别</th><th scope="col">内容</th></tr></thead><tbody>' + body + "</tbody></table></section>"
    )


def _pct(value: Any) -> str:
    return "--" if value is None else f"{value * 100:.1f}%"


def _expiry_panel(expiry: dict[str, Any]) -> str:
    e = _e
    items = expiry.get("items", [])
    body = "".join(
        f'<tr class="{e(item.get("tier") or ("expired" if item["expired"] else "soon"))}"><td>{e(item["name"])}</td>'
        f'<td>{e(fmt_dt(item["expires_at"]))}</td>'
        f'<td><span data-countdown data-target="{e(item["expires_at"])}" data-expired-text="已到期">{"已到期" if item["expired"] else "还 " + e(item["remaining"])}</span></td>'
        f'<td>{e(item.get("tier_label") or "")}</td><td>{"已提醒" if item.get("reminded") else "未提醒"}</td>'
        f"<td>{e(_fmt_amount(item['balance']))}</td></tr>"
        for item in items
    ) or '<tr><td colspan="6">没有在阈值内到期的积分。</td></tr>'
    return (
        '<section class="panel" id="expiry" aria-labelledby="expiry-title"><h2 id="expiry-title">临期清单</h2>'
        f'<p class="panel-note">{len(items)} 项（其中已到期 {e(expiry.get("expired", 0))} 项），按到期时间从近到远，剩余时间每秒刷新。'
        "分级：24 小时内为紧急，3 天内为临近。列出范围取 schedule.expiry_remind_hours，可用 tools.&lt;id&gt;.expiry_remind_hours 按工具覆盖。</p>"
        "<table><thead><tr><th scope=\"col\">工具</th><th scope=\"col\">到期时间</th><th scope=\"col\">剩余</th>"
        '<th scope="col">分级</th><th scope="col">提醒</th><th scope="col">余额</th></tr></thead>'
        f"<tbody>{body}</tbody></table></section>"
    )


def _stats_panel(stats: dict[str, Any]) -> str:
    e = _e
    summary = stats.get("summary", {})
    if summary.get("attempts"):
        rate = f'自动领取尝试 {summary["attempts"]} 次：成功 {summary["ok"]}，失败 {summary["failed"]}，成功率 {_pct(summary.get("success_rate"))}'
    else:
        rate = "暂无自动领取运行记录"
    rows = "".join(
        f'<tr><td>{e(entry["tool_id"])}</td><td>{entry["claims"]}</td><td>{entry["attempts"]}</td><td>{entry["ok"]}</td><td>{entry["failed"]}</td>'
        f"<td>{_pct(entry.get('success_rate'))}</td></tr>"
        for entry in stats.get("per_tool", [])
    ) or '<tr><td colspan="6">暂无记录</td></tr>'
    reasons = "，".join(f'{e(reason["code"])} {reason["count"]}' for reason in stats.get("failure_reasons", [])) or "无"
    return (
        '<section class="panel" id="stats" aria-labelledby="stats-title"><h2 id="stats-title">领取统计</h2>'
        f'<p class="panel-note">共 {e(summary.get("claims", 0))} 次领取，覆盖 {e(summary.get("claim_days", 0))} 天，'
        f'当前连续 {e(summary.get("current_streak_days", 0))} 天；{e(rate)}。</p>'
        "<table><thead><tr><th scope=\"col\">工具</th><th scope=\"col\">领取</th><th scope=\"col\">尝试</th>"
        '<th scope="col">成功</th><th scope="col">失败</th><th scope="col">成功率</th></tr></thead>'
        f"<tbody>{rows}</tbody></table>"
        f'<p class="panel-note">失败原因：{reasons}</p>'
        '<p class="panel-note">基于本地记录（运行摘要只保留最近 200 次）；「成功」= 按钮变为已领取，不核验余额。</p></section>'
    )


def _plan_panel(plan: dict[str, Any]) -> str:
    e = _e
    rows = "".join(
        f'<tr><td>{e(item["name"])}</td><td>{e(item["kind"])}</td><td>{e(item["label"])}'
        + (f'<br><small>{e(item["error_code"])}</small>' if item.get("error_code") and item["state"] != "claimed" else "")
        + f'</td><td>{e(fmt_dt(item["scheduled_at"]))}</td><td>{e(fmt_dt(item["next_at"]))}</td></tr>'
        for item in plan.get("items", [])
    ) or '<tr><td colspan="5">没有启用的工具。</td></tr>'
    busy = '<p class="alert" role="alert">另一个领取进程正在运行（claim.lock 被占用），现在不应再启动 claim。</p>' if plan.get("busy") else ""
    runnable = "、".join(plan["runnable"]) if plan.get("runnable") else "无"
    return (
        '<section class="panel" id="plan" aria-labelledby="plan-title"><h2 id="plan-title">领取调度计划</h2>'
        f'<p class="panel-note">下次运行：{e(fmt_dt(plan.get("next_run_at")))}；现在可运行：{e(runnable)}。</p>{busy}'
        "<table><thead><tr><th scope=\"col\">工具</th><th scope=\"col\">类型</th><th scope=\"col\">状态</th>"
        '<th scope="col">本轮计划时刻</th><th scope="col">下次</th></tr></thead>'
        f"<tbody>{rows}</tbody></table>"
        '<p class="panel-note">只做计算与预览，不会自动领取；到点执行仍需 cron 等外部定时器调用 claim --all。</p></section>'
    )


def _insights_panels(insights: dict[str, Any] | None) -> tuple[str, dict[str, str]]:
    """看板附加面板（临期 / 统计 / 调度计划）与各工具的临期状态；读取失败时给出可见的错误状态。"""
    e = _e
    if not insights:
        return "", {}
    if not insights.get("ok", True):
        return (
            '<section class="panel" role="alert"><h2>临期清单 / 领取统计 / 调度计划</h2>'
            f'<p class="alert">读取失败：{e(insights.get("error", ""))}</p></section>'
        ), {}
    expiry = insights.get("expiry", {})
    states = {item["tool_id"]: ("expired" if item["expired"] else "soon") for item in expiry.get("items", [])}
    html_out = '<div class="insights">' + _expiry_panel(expiry) + _stats_panel(insights.get("stats", {})) + _plan_panel(insights.get("plan", {})) + "</div>"
    return html_out, states


def render_page(snapshot: dict[str, Any], token: str, insights: dict[str, Any] | None = None) -> str:
    """服务端渲染看板页面。所有动态文本都经过 HTML 转义。"""
    e = _e
    now = parse_iso(snapshot["now"])
    tools = snapshot.get("tools", [])
    summary = snapshot.get("summary", {})
    boundaries = [t["next_refresh_at"] for t in tools]
    next_boundary = min(boundaries) if boundaries else ""

    notice = ""
    if snapshot.get("config_missing"):
        notice = (
            '<div class="notice">未找到 config.json，当前使用默认配置（启动命令尚未配置）。'
            "运行 <code>python3 -m app init</code> 生成配置文件，或参考 config.example.json 手动创建。</div>"
        )
    panels, expiry_states = _insights_panels(insights)
    cards = "".join(_card(tool, now, index, expiry_states.get(tool["id"])) for index, tool in enumerate(tools)) or '<p class="hint">没有启用的工具。</p>'
    paths = snapshot.get("paths", {})
    config_note = "" if paths.get("config_exists") else "（不存在，可运行 python3 -m app init 生成）"
    return (
        "<!doctype html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<meta name="aich-token" content="{e(token)}">'
        f"<title>{e(APP_NAME)} · {e(APP_NAME_EN)}</title><style>{CSS}</style></head>\n"
        f'<body data-next-boundary="{e(next_boundary)}"><a class="skip" href="#tools">跳到工具列表</a>'
        '<div id="toast" role="status" aria-live="polite"></div>'
        f'<header class="topbar"><div><h1>{e(APP_NAME)}<span class="sub">{e(APP_NAME_EN)}</span></h1></div>'
        f'<div class="clock">{e(fmt_dt(now))}</div></header><div class="wrap">'
        f"{notice}"
        '<section class="summary">'
        f'<div class="stat"><b>{e(summary.get("claimed", 0))} / {e(summary.get("total", 0))}</b><span>本轮已领</span></div>'
        f'<div class="stat"><b>{e(summary.get("unclaimed", 0))}</b><span>待领取</span></div>'
        f'<div class="stat"><b>{e(summary.get("attention", 0))}</b><span>需手动处理</span></div>'
        f'<div class="stat"><b>+{e(_fmt_amount(summary.get("daily_total", 0)))}</b><span>每日可领合计</span></div>'
        f"</section>{_balance_strip(tools)}<main id=\"tools\" tabindex=\"-1\">{TOOLBAR}<div class=\"grid\" id=\"tool-grid\">{cards}</div>"
        '<p class="hint" id="filter-empty" role="status" hidden>没有匹配的工具。</p></main>' 
        f"{_schedule_panel(snapshot.get('schedule', {}))}"
        f"{panels}"
        f"{_events_panel(snapshot.get('events', []))}"
        f"<footer>配置文件：{e(paths.get('config', ''))}{e(config_note)}<br>数据文件：{e(paths.get('data', ''))} · "
        f"日志：{e(paths.get('log', ''))} · 版本 {e(snapshot.get('version', ''))} · 时间均为本机本地时间</footer>"
        f"</div><script>{JS}</script></body></html>\n"
    )
