"""命令行入口：``python3 -m app`` 启动看板；``python3 -m app <子命令>`` 执行 CLI。

子命令：serve（默认）/ status / list / steps / mark / balance / open / claim / schedule / init
"""
from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
import threading
from pathlib import Path
from typing import Any

from . import APP_NAME, APP_NAME_EN, __version__
from .adapters import ClaimOutcome, ClaimStatus, all_adapters, get_adapter, unregistered_adapters
from .config import EXAMPLE_CONFIG_FILE, Config, ConfigError, load_config, resolve_config_path
from .core import display_width, fmt_dt, pad
from .hub import Hub
from .log import setup_logging
from .planning import build_plan, format_plan
from .redact import redact, redact_obj
from .stats import build_stats, export_data, format_stats
from .wizard import check_config, collect_answers, format_issues, write_target
from .reliability import attach_error
from .scheduler import Scheduler
from .server import DashboardServer

SOURCE_LABEL = {"web": "网页标记", "cli": "命令行标记", "auto": "自动领取"}


# ---- 工具函数 --------------------------------------------------------------
def _print(message: str = "") -> None:
    print(message)


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


def _configure_stdout() -> None:
    # Windows 控制台默认不是 UTF-8，避免中文输出报错
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def _log_level(name: str | None) -> int | None:
    if not name:
        return None
    level = getattr(logging, name.upper(), None)
    if not isinstance(level, int):
        raise ConfigError(f"无效的日志级别：{name}")
    return level


def _load(args: argparse.Namespace) -> Config:
    config = load_config(args.config)
    if getattr(args, "data", None):
        config.set_data_file(args.data)
    return config


def _make_hub(args: argparse.Namespace, console_level: int | None = logging.WARNING) -> Hub:
    config = _load(args)
    log = setup_logging(config.log_file, console_level=_log_level(args.log_level) or console_level)
    for warning in config.warnings:
        log.warning("配置提示：%s", warning)
    return Hub(config)


def _state_label(tool: dict[str, Any]) -> str:
    if tool["attention"]:
        return "需处理"
    if tool["claimed"]:
        return "已领"
    # 批次型活动（如 ZCode Weekend Build）当前不在可领取时段
    return "未开放" if tool.get("window_open") is False else "可领"


def _amount_text(adapter: Any) -> str:
    """额度展示：每日积分，或批次型活动自带的文案。"""
    return getattr(adapter, "amount_label", "") or f"每日 {adapter.daily_amount} 积分"


def _amount_short(adapter: Any) -> str:
    """CLI 表格的“每日/额度”列：批次型活动用简短文案，避免把 1 亿 tokens 写成“每日”。"""
    return getattr(adapter, "amount_short", "") or str(adapter.daily_amount)


def _refresh_short(adapter: Any, tool: dict[str, Any] | None = None) -> str:
    """CLI 表格的“刷新”列：批次型活动显示批次时刻，其余显示刷新时刻（未知时带 *）。"""
    label = getattr(adapter, "refresh_label", "")
    if label:
        return label
    refresh = adapter.refresh_time or ""
    if tool is not None:
        refresh = tool["effective_refresh_time"] + ("" if tool["refresh_time_known"] else "*")
    elif not refresh:
        refresh = "默认*"
    return refresh


def _print_table(rows: list[list[str]]) -> None:
    widths = [max(display_width(row[i]) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        _print("  ".join(pad(cell, widths[i]) for i, cell in enumerate(row)).rstrip())


# ---- 子命令 ---------------------------------------------------------------
def cmd_serve(args: argparse.Namespace) -> int:
    config = _load(args)
    log = setup_logging(config.log_file, console_level=_log_level(args.log_level) or logging.INFO)
    for warning in config.warnings:
        log.warning("配置提示：%s", warning)

    host = args.host or config.server["host"]
    port = args.port if args.port is not None else config.server["port"]
    if host not in ("127.0.0.1", "localhost", "::1"):
        log.warning("看板监听在 %s（非本机回环地址），同一网络内的其它机器也能访问，请确认这是你想要的。", host)

    hub = Hub(config)
    try:
        server = DashboardServer(hub, host, port)
    except OSError as exc:
        return _fail(f"无法监听 {host}:{port}：{exc}（端口被占用时请用 --port 指定其它端口）")
    hub.dashboard_url = server.url

    open_browser = config.server["open_browser"] if args.open_browser is None else args.open_browser
    use_scheduler = config.schedule["enabled"] if args.scheduler is None else args.scheduler

    _print(f"{APP_NAME} 看板已启动：{server.url}   （Ctrl+C 退出）")
    if config.exists:
        _print(f"配置：{config.file_path}")
    else:
        _print(f"未找到 {config.file_path}，使用默认配置（运行 python3 -m app init 生成，启动命令在 config.json 中配置）")
    _print(f"数据：{hub.store.path}")
    _print("调度：已启用（到点只提醒并打开看板/客户端，不自动领取）" if use_scheduler else "调度：未启用")

    scheduler = None
    if use_scheduler:
        scheduler = Scheduler(hub)
        scheduler.start()
    if open_browser:
        hub.suppress_browser_for(120)  # 启动时已打开看板，避免补提醒再开一个标签页
        threading.Timer(1.0, _open_browser, args=(hub, server.url, log)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        _print("\n正在退出…")
    finally:
        if scheduler is not None:
            scheduler.stop()
        server.shutdown()
    return 0


def _open_browser(hub: Hub, url: str, log: logging.Logger) -> None:
    try:
        if not hub.browser(url):
            log.info("未找到可用浏览器，请手动打开 %s", url)
    except Exception as exc:  # 不同平台浏览器调用差异大，失败只提示
        log.warning("打开浏览器失败：%s（请手动打开 %s）", exc, url)


def cmd_status(args: argparse.Namespace) -> int:
    hub = _make_hub(args)
    snapshot = hub.snapshot()
    if args.json:
        _print(json.dumps(snapshot, ensure_ascii=False, indent=2))
        return 0
    tools = snapshot["tools"]
    if args.tool:
        tools = [t for t in tools if t["id"] == args.tool]
        if not tools:
            return _fail(f"未知或未启用的工具：{args.tool}")
    summary = snapshot["summary"]
    _print(f"{APP_NAME} · {fmt_dt(snapshot['now'])} · 本轮已领 {summary['claimed']}/{summary['total']} · 需处理 {summary['attention']}")
    reminders = {item["id"]: item["next_reminder_at"] for item in snapshot["schedule"]["items"]}
    rows = [["ID", "工具", "每日", "刷新", "本轮状态", "余额", "下次可领", "下次提醒"]]
    for tool in tools:
        open_now = not tool["claimed"] and tool.get("window_open") is not False
        next_claim = "现在可领" if open_now else fmt_dt(tool["next_claim_at"])
        balance = "--" if tool["balance"] is None else str(tool["balance"])
        amount = tool.get("amount_short") or str(tool["daily_amount"])
        rows.append([tool["id"], tool["name"], amount, _refresh_short(get_adapter(tool["id"]), tool), _state_label(tool), balance, next_claim, fmt_dt(reminders.get(tool["id"]))])
    _print_table(rows)
    _print("* 表示适配器未提供刷新时刻，按 config.json 的 default_refresh_time（默认 00:00）计算；时间均为本机本地时间（批次型活动按 Asia/Shanghai 计算批次）。")
    for tool in tools:
        if tool["attention"]:
            _print(f"  ⚠ {tool['name']} 需要手动处理：{tool['attention'].get('message', '')}")
    return 0


SOURCE_LEVEL_LABEL = {
    "official_verified": "官方文档（客户端未实测）",
    "community_unverified": "社区口径（未核实）",
}


def _auto_claim_text(capability: dict[str, Any]) -> str:
    """自动领取能力的如实文案：已验证 / 未验证 / 不支持（安全占位）。"""
    label = capability["auto_claim_label"]
    if capability["auto_claim"] == "unsupported":
        return f"{label}（{capability['auto_claim_short'] or '安全占位'}）"
    return label


def cmd_list(args: argparse.Namespace) -> int:
    _load(args)  # 加载配置（含外部适配器模块）
    if args.capabilities:
        rows = [["ID", "工具", "自动领取", "验证情况 / 原因", "资料等级", "注册"]]
        for adapter in all_adapters() + unregistered_adapters():
            capability = adapter.capability()
            rows.append(
                [
                    adapter.id,
                    adapter.name,
                    capability["auto_claim_label"],
                    capability["auto_claim_note"] or "--",
                    SOURCE_LEVEL_LABEL.get(capability["source_level"], capability["source_level"] or "--"),
                    "是" if capability["registered"] else "否（不进看板 / claim --all）",
                ]
            )
        _print_table(rows)
        _print("说明：已验证 = 真实客户端上自动领取成功过；未验证 = 有点击路径但无真实成功样本；不支持 = 不点击，只能手动领取后标记。")
        return 0
    rows = [["ID", "工具", "每日 / 额度", "刷新 / 批次", "自动领取", "登录检测"]]
    for adapter in all_adapters():
        desc = adapter.describe()
        rows.append(
            [
                adapter.id,
                adapter.name,
                _amount_short(adapter),
                _refresh_short(adapter),
                _auto_claim_text(adapter.capability()),
                "是" if desc["detect_login"] else "否（安全占位）",
            ]
        )
    _print_table(rows)
    return 0


def cmd_steps(args: argparse.Namespace) -> int:
    _load(args)
    adapter = get_adapter(args.tool)
    if adapter is None:
        return _fail(f"未知工具：{args.tool}")
    _print(f"{adapter.name}（{adapter.id}）{_amount_text(adapter)} · 刷新 {_refresh_short(adapter)}")
    for index, step in enumerate(adapter.claim_steps, 1):
        _print(f"  {index}. {step}")
    return 0


def cmd_mark(args: argparse.Namespace) -> int:
    hub = _make_hub(args)
    if args.all:
        targets = [adapter.id for adapter in hub.adapters()]
    elif args.tool:
        targets = [args.tool]
    else:
        return _fail("请指定工具 ID，或使用 --all 标记全部未领工具")
    for tool_id in targets:
        name = hub.name_of(tool_id)
        if args.undo:
            removed = hub.unclaim(tool_id)
            _print(f"{name}：已撤销本轮标记（移除 {removed} 条记录）" if removed else f"{name}：本轮没有可撤销的记录")
        else:
            status, changed = hub.mark_claimed(tool_id, source="cli")
            when = fmt_dt(status["claimed_today_at"])
            _print(f"{name}：已标记领取 +{status['daily_amount']}（{when}）" if changed else f"{name}：本轮已标记过（{when}）")
    return 0


def cmd_balance(args: argparse.Namespace) -> int:
    hub = _make_hub(args)
    try:
        status = hub.set_balance(args.tool, args.amount, unit=args.unit)
    except ValueError as exc:
        return _fail(str(exc))
    _print(
        f"{status['name']}：余额已记录为 {status['balance']} {status['balance_unit']}（手动录入，工具未核验；"
        f"{fmt_dt(status['balance_updated_at'])}）。请以客户端显示为准。"
    )
    return 0


def cmd_open(args: argparse.Namespace) -> int:
    hub = _make_hub(args)
    outcome = hub.open(args.tool)
    _print(outcome["message"])
    return 0 if outcome["ok"] else 1


# 视为“无需人工处理”的领取结果：成功 / 已领（不重复点）/ dry-run 识别为可领 / 批次型活动当前未开放
CLAIM_OK_STATUSES = {ClaimStatus.SUCCESS, ClaimStatus.ALREADY_CLAIMED, ClaimStatus.WOULD_CLAIM, ClaimStatus.NOT_OPEN}


def cmd_claim(args: argparse.Namespace) -> int:
    hub = _make_hub(args)
    if args.all and args.tool:
        return _fail("--all 与具体工具 ID 不能同时使用")
    if not args.all and not args.tool:
        return _fail("请指定工具 ID（workbuddy / qoder-cn / trae-cn / zcode），或使用 --all 处理全部已启用工具")
    targets = [adapter.id for adapter in hub.adapters()] if args.all else [args.tool]
    for tool_id in targets:
        if get_adapter(tool_id) is None:
            return _fail(f"未知工具：{tool_id}")
    # 单个工具的意外异常只记为该工具的 error，不中断其余工具（循环加固）；真实运行会留下一条运行摘要
    outcomes = hub.run_claims(targets, dry_run=args.dry_run, allow_repeat_click=args.retry_click)
    results: list[dict[str, Any]] = []
    exit_code = 0
    summary = {"ok": 0, "attention": 0, "not_open": 0, "by_code": {}}
    for tool_id, outcome in zip(targets, outcomes):
        attach_error(outcome)
        name = hub.name_of(tool_id)
        if outcome.status not in CLAIM_OK_STATUSES:
            exit_code = 1
        if outcome.status is ClaimStatus.NOT_OPEN:
            summary["not_open"] += 1
        elif outcome.status in CLAIM_OK_STATUSES:
            summary["ok"] += 1
        else:
            summary["attention"] += 1
        error = outcome.detail.get("error")
        if isinstance(error, dict) and error.get("code"):
            summary["by_code"][error["code"]] = summary["by_code"].get(error["code"], 0) + 1
        results.append({"tool_id": tool_id, "name": name, **outcome.to_dict()})
    if args.json:
        _print(json.dumps(redact_obj({"dry_run": bool(args.dry_run), "exit_code": exit_code, "summary": summary, "results": results}), ensure_ascii=False, indent=2))
        return exit_code
    for result in results:
        detail = result.get("detail") or {}
        error = detail.get("error") or {}
        _print(f"[{result['status']}] {result['name']}：{result['message']}")
        if error.get("code") and error["code"] != result["status"]:
            _print(f"  错误码：{error['code']}（{error.get('label') or ''}" + ("，可稍后重试" if error.get("retryable") else "，需人工处理") + "）")
        elif error.get("retryable"):
            _print("  该失败可稍后重试（未发生领取点击）")
        if detail.get("repeat_click_blocked"):
            _print("  本轮已自动点击过且未验证成功：本次只识别未点击；确认未到账可加 --retry-click 再点一次")
        screenshots = detail.get("screenshots") or []
        if screenshots:
            _print(f"  截图证据：{screenshots[-1]}")
    _print(f"汇总：正常 {summary['ok']}，需处理 {summary['attention']}，未开放 {summary['not_open']}")
    return exit_code


def cmd_plan(args: argparse.Namespace) -> int:
    """调度计划：只计算与预览，绝不执行真实领取。``--dry-run`` 只对到点 / 错过窗口的工具做“导航 + 识别”。"""
    hub = _make_hub(args)
    plan = build_plan(hub)
    dry_results = []
    if getattr(args, "dry_run", False) and plan["runnable"]:
        outcomes = hub.run_claims(plan["runnable"], dry_run=True)
        dry_results = [
            {"tool_id": outcome_tool, "status": outcome.status.value, "clicked": bool((outcome.detail or {}).get("clicked")), "code": ((outcome.detail or {}).get("error") or {}).get("code")}
            for outcome_tool, outcome in zip(plan["runnable"], outcomes)
        ]
    if args.json:
        _print(json.dumps(redact_obj({**plan, "dry_run": dry_results or None}), ensure_ascii=False, indent=2))
        return 0
    _print(format_plan(plan))
    for result in dry_results:
        _print(f"  [dry-run {result['status']}] {result['tool_id']}" + (f" · {result['code']}" if result.get("code") else "") + "（未点击）")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    """领取历史统计（只读本地记录）。"""
    hub = _make_hub(args)
    stats = build_stats(hub, days=args.days)
    if args.json:
        _print(json.dumps(redact_obj(stats), ensure_ascii=False, indent=2))
    else:
        _print(format_stats(stats))
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    """导出领取 / 运行记录为 CSV 或 JSON（脱敏）；默认输出到终端，``--out`` 写入文件。"""
    hub = _make_hub(args)
    text = export_data(hub, fmt=args.format, days=args.days)
    if not args.out:
        _print(text.rstrip("\n"))
        return 0
    path = Path(args.out).expanduser()
    path.write_text(text, encoding="utf-8-sig" if args.format == "csv" else "utf-8")  # CSV 带 BOM：表格软件才能识别 UTF-8
    _print(f"已导出 {args.format.upper()} 到 {redact(str(path))}")
    return 0


def cmd_expiry(args: argparse.Namespace) -> int:
    """即将 / 已到期的积分清单（只计算，不提醒、不打开客户端）。"""
    hub = _make_hub(args)
    listing = hub.expiry_list(args.hours)
    if args.json:
        _print(json.dumps(redact_obj(listing), ensure_ascii=False, indent=2))
        return 0
    if not listing["items"]:
        _print(f"临期清单 · {fmt_dt(listing['now'])}：没有在阈值内到期的积分。")
        return 0
    _print(f"临期清单 · {fmt_dt(listing['now'])}：{listing['count']} 项（其中已到期 {listing['expired']} 项）")
    for item in listing["items"]:
        state = "已到期" if item["expired"] else f"剩 {item['remaining']}"
        balance = f" · 余额 {item['balance']:g}" if isinstance(item["balance"], (int, float)) else ""
        _print(f"  [{state}] {item['tool_id']} · 到期 {fmt_dt(item['expires_at'])} · 阈值 {item['threshold_hours']:g} 小时{balance}")
    return 0


def cmd_wizard(args: argparse.Namespace) -> int:
    """配置向导：--check 只读校验；--example 输出示例；--print 只打印不写文件；默认交互生成。"""
    if args.example:
        _print(EXAMPLE_CONFIG_FILE.read_text(encoding="utf-8").rstrip())
        return 0
    try:
        config = _load(args)
    except ConfigError as exc:
        _print(f"配置错误：{redact(str(exc))}")
        return 1
    setup_logging(config.log_file, console_level=logging.WARNING)
    if args.check:
        issues = check_config(config)
        _print(format_issues(issues))
        return 1 if any(issue["level"] == "error" for issue in issues) else 0
    try:
        data = collect_answers(config.data, input_fn=input, output_fn=_print)
    except EOFError:
        _print("当前不是交互式终端，无法提问。可改用：--check 校验现有配置、--example 输出示例，或在交互式终端里运行。")
        return 2
    try:
        generated = Config(data, config.file_path, exists=True)
        generated.validate()
    except ConfigError as exc:
        _print(f"生成的配置不合法：{redact(str(exc))}")
        return 2
    target = Path(args.out).expanduser() if args.out else write_target(config, force=args.force)
    if target.resolve() != config.file_path.resolve():
        _print(f"提示：{redact(str(config.file_path))} 已存在，不会覆盖；将写到 {redact(str(target))}（加 --force 才覆盖）。")
    _print("\n生成的配置（敏感内容已脱敏）：")
    _print(json.dumps(redact_obj(data), ensure_ascii=False, indent=2))
    if args.print_only:
        return 0
    if not args.yes and not _confirm(f"写入 {redact(str(target))}？"):
        _print("已取消，未写入任何文件。")
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _print(f"已写入 {redact(str(target))}。运行 python3 -m app wizard --check 可再次校验。")
    return 0


def _confirm(question: str) -> bool:
    try:
        answer = input(f"{question} [y/N]: ").strip().lower()
    except EOFError:
        return False
    return answer in ("y", "yes", "是")


def cmd_schedule(args: argparse.Namespace) -> int:
    if args.preview:
        args.json = getattr(args, "json", False)
        return cmd_plan(args)
    hub = _make_hub(args)
    if args.run:
        fired = hub.check_and_remind()
        if not fired:
            _print("没有到期的提醒。")
        for reminder in fired:
            _print(f"已提醒：{reminder.message}")
        return 0
    info = hub.schedule_info()
    if args.json:
        _print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    _print(f"调度：{'已启用' if info['enabled'] else '未启用'}（看板运行时由内置线程每 {info['tick_seconds']} 秒检查一次；"
           f"错过时间补提醒：{'是' if info['catch_up'] else '否'}）")
    _print(f"到点动作：记录提醒 + 写日志 + 打开看板（{info['dashboard_url']}）；打开客户端：{'是' if info['open_clients'] else '否'}；"
           f"桌面通知命令：{'已配置' if info['notify_command_configured'] else '未配置'}")
    rows = [["ID", "工具", "提醒时间", "下次提醒", "本轮"]]
    for item in info["items"]:
        rows.append([item["id"], item["name"], item["remind_at"] or "--", fmt_dt(item["next_reminder_at"]), "已领，跳过本轮" if item["claimed"] else "待领取"])
    _print_table(rows)
    _print("说明：到点只提醒并打开看板/客户端，不会自动登录、领取或绕过验证码。")
    _print("不常开看板时可用系统定时器调用一次性检查：")
    _print("  cron:      5 10 * * * cd <项目目录> && python3 -m app schedule --run")
    _print("  Windows:   任务计划程序 → 操作 pythonw.exe，参数 -m app schedule --run，起始于 <项目目录>")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    target = resolve_config_path(args.config)
    if target.exists() and not args.force:
        _print(f"配置文件已存在：{target}（如需从示例覆盖请加 --force）")
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(EXAMPLE_CONFIG_FILE, target)
    _print(f"已生成配置文件：{target}")
    _print("下一步：按需填写 tools.<id>.launch_command（一键打开客户端），然后运行 python3 -m app")
    return 0


# ---- 参数解析 -------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    # 全局选项既可放在子命令前，也可放在子命令后；子命令级用 SUPPRESS 以免覆盖前面已解析的值
    common = argparse.ArgumentParser(add_help=False)
    for flag in ("--config", "--data", "--log-level"):
        common.add_argument(flag, default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(
        prog="python3 -m app",
        description=f"{APP_NAME}（{APP_NAME_EN}）— 统一管理 AI 编程工具每日积分的本地看板。不带参数即启动看板。",
    )
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument("--config", default=None, help="配置文件路径（默认：项目目录下 config.json，或环境变量 AICH_CONFIG）")
    parser.add_argument("--data", default=None, help="数据文件路径（默认：config.json 的 data_file，或环境变量 AICH_DATA_FILE）")
    parser.add_argument("--log-level", default=None, help="终端日志级别 DEBUG/INFO/WARNING/ERROR")
    sub = parser.add_subparsers(dest="command", metavar="command")

    p = sub.add_parser("serve", aliases=["dashboard", "web"], parents=[common], help="启动本地网页看板（默认命令）")
    p.add_argument("--host", help="监听地址（默认取 config.json 的 server.host，即 127.0.0.1）")
    p.add_argument("--port", type=int, help="监听端口（默认取 config.json 的 server.port，即 8765）")
    p.add_argument("--no-browser", dest="open_browser", action="store_false", default=None, help="启动后不自动打开浏览器")
    p.add_argument("--no-scheduler", dest="scheduler", action="store_false", default=None, help="不启动内置调度线程")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("status", parents=[common], help="查看各工具本轮领取状态")
    p.add_argument("tool", nargs="?", help="只看某个工具 ID")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("list", aliases=["adapters"], parents=[common], help="列出已注册的适配器；--capabilities 如实标注全部适配器（含未注册骨架）的自动领取能力")
    p.add_argument("--capabilities", action="store_true", help="列出自动领取能力：已验证 / 未验证 / 不支持，含未注册的第二批骨架")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("steps", parents=[common], help="显示某工具的领取入口步骤")
    p.add_argument("tool")
    p.set_defaults(func=cmd_steps)

    p = sub.add_parser("mark", parents=[common], help="标记本轮已领（--undo 撤销，--all 标记全部未领工具）")
    p.add_argument("tool", nargs="?")
    p.add_argument("--undo", action="store_true", help="撤销本轮标记")
    p.add_argument("--all", action="store_true", dest="all", help="标记全部未领工具")
    p.set_defaults(func=cmd_mark)

    p = sub.add_parser("balance", parents=[common], help="手动更新余额")
    p.add_argument("tool")
    p.add_argument("amount")
    p.add_argument("--unit", default=None, help="单位（默认取适配器声明：积分 / tokens）")
    p.set_defaults(func=cmd_balance)

    p = sub.add_parser("open", parents=[common], help="一键打开客户端（需在 config.json 配置启动命令）")
    p.add_argument("tool")
    p.set_defaults(func=cmd_open)

    p = sub.add_parser("claim", parents=[common], help="UI 自动领取：激活客户端→导航→识别→仅未领时点击一次（--dry-run 只识别不点击）")
    p.add_argument("tool", nargs="?", help="工具 ID（workbuddy / qoder-cn / trae-cn / zcode）；或用 --all")
    p.add_argument("--all", action="store_true", dest="all", help="依次处理全部已启用工具")
    p.add_argument("--dry-run", action="store_true", help="只启动/激活并导航识别，不点击领取")
    p.add_argument("--retry-click", dest="retry_click", action="store_true", help="本轮已自动点击过且未验证成功时允许再点击一次（默认只识别不点击，防重复领取）")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    p.set_defaults(func=cmd_claim)

    p = sub.add_parser("plan", aliases=["preview"], parents=[common], help="调度计划（只计算与预览，不执行领取）：下次运行、错过窗口补跑判定、冲突、抖动")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    p.add_argument("--dry-run", dest="dry_run", action="store_true", help="对到点 / 错过窗口的工具只做导航 + 识别（不点击、不落盘）")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("schedule", parents=[common], help="查看调度/提醒计划；--run 立即执行一次到期提醒（供 cron 等外部定时器调用）；--preview 领取调度计划")
    p.add_argument("--run", action="store_true", help="检查并触发当前到期的提醒")
    p.add_argument("--preview", action="store_true", help="改为输出领取调度计划（等同于 plan）")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    p.set_defaults(func=cmd_schedule)

    p = sub.add_parser("stats", parents=[common], help="领取历史统计：按工具 / 按天的次数、成功率、失败原因分布（只读本地记录）")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    p.add_argument("--days", type=int, default=None, help="只统计最近 N 天（默认全部）")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("export", parents=[common], help="导出领取 / 运行记录（脱敏）为 CSV 或 JSON")
    p.add_argument("--format", choices=("csv", "json"), default="csv", help="输出格式（默认 csv）")
    p.add_argument("--days", type=int, default=None, help="只导出最近 N 天（默认全部）")
    p.add_argument("--out", default=None, help="写入文件（默认输出到终端）")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("expiry", parents=[common], help="即将 / 已到期的积分清单（只计算，不提醒；阈值默认取 schedule.expiry_remind_hours）")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    p.add_argument("--hours", type=float, default=None, help="覆盖阈值：列出 N 小时内到期的积分")
    p.set_defaults(func=cmd_expiry)

    p = sub.add_parser("wizard", parents=[common], help="配置向导：交互式生成 config.json（不询问密码 / token）；--check 只读校验；--example 输出示例")
    p.add_argument("--check", action="store_true", help="只读校验现有配置并列出问题（不发任何请求）")
    p.add_argument("--example", action="store_true", help="输出配置示例（config.example.json）")
    p.add_argument("--print", dest="print_only", action="store_true", help="交互生成后只打印，不写文件")
    p.add_argument("--out", default=None, help="写入到指定文件（默认：config.json；已存在则 config.new.json）")
    p.add_argument("--force", action="store_true", help="允许覆盖已有的 config.json")
    p.add_argument("--yes", action="store_true", help="跳过写入前的确认")
    p.set_defaults(func=cmd_wizard)

    p = sub.add_parser("init", parents=[common], help="从 config.example.json 生成 config.json")
    p.add_argument("--force", action="store_true", help="覆盖已存在的 config.json")
    p.set_defaults(func=cmd_init)
    return parser


GLOBAL_VALUE_FLAGS = {"--config", "--data", "--log-level"}


def _has_subcommand(argv: list[str]) -> bool:
    """第一个非选项 token 是否为子命令（全局选项的值会被跳过）。"""
    index = 0
    while index < len(argv):
        token = argv[index]
        if not token.startswith("-"):
            return True
        index += 2 if token in GLOBAL_VALUE_FLAGS else 1
    return False


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    _configure_stdout()
    parser = build_parser()
    if argv and argv[0] in ("--version", "-V"):
        _print(f"{APP_NAME} {__version__}")
        return 0
    if argv and argv[0] == "help":
        parser.print_help()
        return 0
    if not _has_subcommand(argv):
        argv.insert(0, "serve")  # 不带子命令（或只有选项）→ 启动看板
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ConfigError as exc:
        return _fail(f"配置错误：{exc}")
    except KeyError as exc:
        return _fail(f"未知工具：{exc.args[0] if exc.args else exc}")
    except KeyboardInterrupt:
        return 130
