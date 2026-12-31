"""配置向导：交互式生成 config.json、只读校验现有配置、输出示例。

- **绝不询问密码 / token**；启动命令、通知命令等由用户自行填写，本模块不提供任何“代填”。
- 看起来含密钥的输入（``redact.looks_secret``）只在终端提示「含敏感内容」；本模块不写任何日志，
  打印到终端的配置预览经 ``redact_obj`` 脱敏，校验输出经 ``redact`` 脱敏。
- 默认不覆盖已有的 config.json：文件已存在时写到同目录的 config.new.json，除非 ``--force``。
"""
from __future__ import annotations

import copy
import json
import shlex
from pathlib import Path
from typing import Any, Callable

from .adapters import all_adapters
from .config import DEFAULTS, Config, ConfigError
from .redact import looks_secret, redact

NEW_CONFIG_NAME = "config.new.json"
YES = ("y", "yes", "是")
NO = ("n", "no", "否")


def _ask(question: str, default: str, input_fn: Callable[[], str], output_fn: Callable[[str], None]) -> str:
    suffix = f" [{default}]" if default != "" else ""
    output_fn(f"{question}{suffix}: ")
    answer = (input_fn() or "").strip()
    return answer if answer else default


def _ask_bool(question: str, default: bool, input_fn: Callable[[], str], output_fn: Callable[[str], None]) -> bool:
    marker = "Y/n" if default else "y/N"
    answer = _ask(question, marker, input_fn, output_fn).lower()
    if answer == marker.lower():
        return default
    if answer in YES:
        return True
    if answer in NO:
        return False
    output_fn("  请输入 y 或 n。")
    return _ask_bool(question, default, input_fn, output_fn)


def _number(value: str) -> float | int | None:
    number = float(value)
    return int(number) if number.is_integer() else number


def collect_answers(
    existing: dict[str, Any],
    *,
    input_fn: Callable[[], str] = input,
    output_fn: Callable[[str], None] = print,
) -> dict[str, Any]:
    """按顺序提问并返回完整的配置数据（内置默认值 + 回答）。已有设置作为默认值，回车即保留。"""
    data = copy.deepcopy(DEFAULTS)
    data.update({k: copy.deepcopy(v) for k, v in existing.items() if k not in ("tools", "schedule")})
    schedule = copy.deepcopy(DEFAULTS["schedule"])
    schedule.update(copy.deepcopy(existing.get("schedule") or {}))
    current_tools = existing.get("tools") or {}
    tools: dict[str, Any] = {}

    output_fn("AI积分管家 配置向导 —— 直接回车使用 [默认值]；不会询问密码 / token。")
    for adapter in all_adapters():
        current = {k: v for k, v in (current_tools.get(adapter.id) or {}).items() if not str(k).startswith("_")}
        capability = adapter.capability()
        output_fn(f"\n· {adapter.name}（{adapter.id}）· 自动领取：{capability['auto_claim_label']}")
        if not _ask_bool("  启用？", bool(current.get("enabled", True)), input_fn, output_fn):
            tools[adapter.id] = {"enabled": False}
            continue
        tool: dict[str, Any] = {"enabled": True}
        command = _ask("  启动命令（客户端可执行文件；留空 = 不配置）", str(current.get("launch_command") or ""), input_fn, output_fn)
        if command:
            tool["launch_command"] = command
        args = _ask("  启动参数（可选，空格分隔）", " ".join(current.get("launch_args") or []), input_fn, output_fn)
        if args:
            tool["launch_args"] = shlex.split(args)
        expiry = _ask("  积分有效天数（可选，用于到期提醒）", str(current.get("expiry_days") or ""), input_fn, output_fn)
        if expiry:
            tool["expiry_days"] = _number(expiry)
        tools[adapter.id] = tool

    output_fn("\n调度")
    schedule["claim_at"] = _ask("  每日领取时刻 HH:MM（供 plan 调度计划使用；留空 = 不排计划）", str(schedule.get("claim_at") or ""), input_fn, output_fn)
    schedule["remind_at"] = _ask("  到点提醒时刻 HH:MM", str(schedule.get("remind_at") or "10:05"), input_fn, output_fn)
    # 通知命令可能是 webhook 等含令牌的内容：已有的值不回显（回车 = 保留），不写日志，只在看起来含密钥时提示
    had_notify = "已配置（回车保留）" if schedule.get("notify_command") else ""
    notify = _ask("  通知命令（可选；如含 webhook 令牌，只会保存在 config.json）", "", input_fn, output_fn)
    if had_notify:
        output_fn(f"  提示：{had_notify}，输入新命令才会替换。")
    if notify:
        schedule["notify_command"] = shlex.split(notify) if not notify.startswith("[") else notify
        if looks_secret(notify):
            output_fn("  提示：该命令含密钥 / 令牌样式的内容。它只会写进 config.json；日志与终端预览会自动脱敏，请勿粘贴到别处。")
    return {**data, "schedule": schedule, "tools": tools}


def check_config(config: Config) -> list[dict[str, str]]:
    """只读检查现有配置，返回问题清单 ``[{level, key, message}]``（消息已脱敏）。

    level：``error``（无法使用）/ ``warning``（建议处理）/ ``info``（提示）。不发任何请求、不启动客户端。
    """
    issues: list[dict[str, str]] = []

    def add(level: str, key: str, message: str) -> None:
        issues.append({"level": level, "key": key, "message": redact(message)})

    if not config.exists:
        add("info", "config", "未找到配置文件，当前使用内置默认配置（可运行 python3 -m app wizard 生成）")
    for warning in config.warnings:
        add("warning", "config", warning)
    for adapter in all_adapters():
        tool = config.tool_config(adapter.id)
        key = f"tools.{adapter.id}"
        if not tool.get("enabled", True):
            add("info", key, "已停用：看板不显示，claim --all 不处理")
            continue
        capability = adapter.capability()
        if not (str(tool.get("launch_command") or "").strip() or str(tool.get("launch_url") or "").strip()):
            add("warning", f"{key}.launch_command", "未配置启动命令：看板只能提示如何配置，无法一键打开客户端或自动领取")
        if capability["auto_claim"] == "unsupported":
            detail = capability["auto_claim_short"] or capability["auto_claim_note"]
            add("info", key, f"自动领取：不支持（{detail}），需手动领取后标记已领")
        elif capability["auto_claim"] == "unverified":
            add("warning", key, f"自动领取：未验证（{capability['auto_claim_note'] or '没有真实成功样本'}）")
        if not tool.get("expiry_days") and not getattr(adapter, "expiry_days", None):
            add("info", f"{key}.expiry_days", "未设置积分有效天数：到期提醒与临期清单不可用")
    schedule = config.schedule
    notify = schedule.get("notify_command")
    if notify:
        text = " ".join(notify) if isinstance(notify, list) else str(notify)
        secret = looks_secret(text)
        add(
            "warning" if secret else "info",
            "schedule.notify_command",
            "已配置通知命令" + ("（含密钥 / 令牌样式的内容：只应保存在 config.json，不要粘贴到日志、文档或聊天里）" if secret else ""),
        )
    elif schedule.get("notify_failure"):
        add("warning", "schedule.notify_failure", "已开启领取失败通知，但没有配置 notify_command，不会发出任何通知")
    if not schedule.get("claim_at"):
        add("info", "schedule.claim_at", "为空：plan 不为每日型工具排计划（只影响调度计划与预览）")
    return issues


def write_target(config: Config, *, force: bool) -> Path:
    """已有配置默认不覆盖：写到 config.new.json；``force=True`` 或文件不存在时才写 config.json。"""
    return config.file_path if (force or not config.file_path.exists()) else config.file_path.with_name(NEW_CONFIG_NAME)


def format_issues(issues: list[dict[str, str]]) -> str:
    level_label = {"error": "错误", "warning": "警告", "info": "提示"}
    lines = [f"  [{level_label.get(issue['level'], issue['level'])}] {issue['key']}：{issue['message']}" for issue in issues]
    counts = {level: sum(1 for issue in issues if issue["level"] == level) for level in level_label}
    verdict = "通过" if not counts["error"] else "发现错误"
    lines.append(f"配置检查：{verdict}（警告 {counts['warning']}，提示 {counts['info']}）")
    return "\n".join(lines)


__all__ = [
    "NEW_CONFIG_NAME",
    "check_config",
    "collect_answers",
    "format_issues",
    "write_target",
]
