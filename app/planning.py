"""调度计划：下次领取运行计算、错过窗口的补跑判定、冲突检测、抖动与预览。

**只做计算与预览，绝不执行真实领取。** 需要真正运行时由用户 / cron 调用 ``python3 -m app claim``；
``plan --dry-run`` 也只做“导航 + 识别”预览，不点击、不落盘。

概念（时间均为看板本地时区 ``AI_CREDITS_TZ``，默认 Asia/Shanghai）：
- **计划时刻 slot**：每日型工具 = 当前领取周期内 ``schedule.claim_at``（默认 10:10，可用
  ``claim_per_tool`` 按工具覆盖）对应的时刻；批次型工具 = 批次开始 + ``batch_offset_minutes``（默认 5）。
- **下次运行 next_run**：所有工具里最早的“尚未到点的 slot”；若已有工具错过窗口则为“现在”。
- **补跑判定**：``now >= slot`` 且仍未领取时，看该工具最近一次真实运行 ``runs``：
  从未运行 / 上次运行早于 slot → ``missed``（需要补跑）；slot 之后运行过但仍未领 → 看上次结果：
  需人工处理（不可重试的错误）→ ``attention``（不自动补跑）；可重试（限流 / 锁被占用等）→ ``missed``。
  ``claim_grace_minutes`` > 0 时超过宽限期不再补跑（``expired``）。
- **冲突**：领取进程锁 ``claim.lock`` 被占用时不应该再启动一次运行（``busy``）。
- **抖动**：``claim_jitter_seconds`` > 0 时下次运行在 slot 之后再加 [0, jitter] 的随机偏移；
  随机数按 (日期, 工具) 播种，同一天多次预览结果一致、不同日期不同，避免整点集中触发。
"""
from __future__ import annotations

import os
import random
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

from .core import parse_hhmm, parse_iso, reminder_datetime, to_iso
from .hub import ClaimLock, Hub

STATE_CLAIMED = "claimed"
STATE_DUE = "due"  # 到点且从未运行过：正常运行（不是补跑）
STATE_MISSED = "missed"  # 错过窗口：需要补跑
STATE_SCHEDULED = "scheduled"  # 尚未到点
STATE_NOT_OPEN = "not_open"
STATE_ATTENTION = "attention"  # 需人工处理，不自动补跑
STATE_EXPIRED = "expired"  # 错过太久，超过宽限期
STATE_UNKNOWN = "unknown"

STATE_LABEL = {
    STATE_CLAIMED: "本轮已领",
    STATE_DUE: "到点待运行",
    STATE_MISSED: "错过窗口，建议补跑",
    STATE_SCHEDULED: "未到点",
    STATE_NOT_OPEN: "未开放",
    STATE_ATTENTION: "需人工处理（不自动补跑）",
    STATE_EXPIRED: "已超过宽限期",
    STATE_UNKNOWN: "无法判断",
}

REASON_NEVER_RUN = "never_run"
REASON_RUN_BEFORE_SLOT = "run_before_slot"
REASON_RETRYABLE = "retryable_error"
REASON_INCOMPLETE = "incomplete"
REASON_MANUAL = "needs_attention"
REASON_GRACE = "grace_elapsed"

RUNNABLE_STATES = (STATE_DUE, STATE_MISSED)


@dataclass
class ToolPlan:
    tool_id: str
    name: str
    kind: str  # daily / batch
    state: str
    reason: str
    label: str
    scheduled_at: str | None  # 本轮的计划时刻
    next_at: str | None  # 下一次计划时刻（尚未到点时即本轮计划时刻）
    period_start: str
    period_end: str
    last_attempt_at: str | None
    error_code: str | None
    jitter_seconds: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _settings(hub: Hub) -> dict[str, Any]:
    sched = hub.config.schedule
    return {
        "claim_at": parse_hhmm(sched.get("claim_at", "10:10")),
        "claim_per_tool": sched.get("claim_per_tool") or {},
        "jitter": max(0.0, float(sched.get("claim_jitter_seconds") or 0)),
        "catch_up": bool(sched.get("claim_catch_up", True)),
        "grace_minutes": max(0.0, float(sched.get("claim_grace_minutes") or 0)),
        "batch_offset_minutes": max(0.0, float(sched.get("batch_offset_minutes", 5) or 0)),
    }


def _last_attempt(runs: list[dict[str, Any]], tool_id: str) -> dict[str, Any] | None:
    """最近一次包含该工具的真实运行（runs 最新在前）。"""
    for run in runs:
        if tool_id in (run.get("tools") or []):
            return run
    return None


def _jitter_for(seed: tuple[str, str], jitter: float) -> float:
    if jitter <= 0:
        return 0.0
    rng = random.Random(f"{seed[0]}:{seed[1]}")
    return float(rng.randint(0, int(jitter)))  # 整秒：与 to_iso 的秒级精度一致


def tool_slot(status: dict[str, Any], adapter: Any, settings: dict[str, Any]) -> datetime | None:
    """本轮的计划领取时刻；无法计算（无 claim_at 的每日型工具）返回 None。"""
    start = parse_iso(status["period_start"])
    if getattr(adapter, "remind_at_period_start", False):  # 批次型：批次开始 + 偏移
        return start + timedelta(minutes=settings["batch_offset_minutes"])
    override = settings["claim_per_tool"].get(adapter.id)
    at = parse_hhmm(override) if override else settings["claim_at"]
    if at is None:
        return None
    return reminder_datetime(start, at)


def plan_tool(
    hub: Hub,
    adapter: Any,
    now: datetime,
    settings: dict[str, Any],
    runs: list[dict[str, Any]],
) -> ToolPlan:
    status = hub.status(adapter.id, now)
    kind = "batch" if status.get("period_kind") == "batch" else "daily"
    slot = tool_slot(status, adapter, settings)
    attention = status.get("attention") or None
    last = _last_attempt(runs, adapter.id)
    last_at = last.get("at") if last else None
    error_code = (attention or {}).get("code") or ((last or {}).get("results", {}).get(adapter.id, {}) or {}).get("code") or None
    state, reason = STATE_UNKNOWN, ""
    scheduled_iso = to_iso(slot) if slot else None

    if status["claimed"]:
        state, reason = STATE_CLAIMED, ""
    elif status.get("window_open") is False:
        state, reason = STATE_NOT_OPEN, ""
    elif slot is None:
        state, reason = STATE_UNKNOWN, "no_claim_at"
    elif now < slot:
        state, reason = STATE_SCHEDULED, ""
    else:
        minutes_late = (now - slot).total_seconds() / 60
        if settings["grace_minutes"] > 0 and minutes_late > settings["grace_minutes"]:
            state, reason = STATE_EXPIRED, REASON_GRACE
        elif attention and not attention.get("retryable"):
            state, reason = STATE_ATTENTION, REASON_MANUAL
        elif not settings["catch_up"] and last_at is not None:
            state, reason = STATE_ATTENTION, "catch_up_disabled"
        elif attention and attention.get("retryable"):
            state, reason = STATE_MISSED, REASON_RETRYABLE
        elif last_at is None or last_at < to_iso(slot):
            state, reason = (STATE_DUE, REASON_NEVER_RUN) if last_at is None else (STATE_MISSED, REASON_RUN_BEFORE_SLOT)
        else:
            # slot 之后运行过但还没领到且没有“需处理”记录：多半是上次没跑完（如锁被占用）→ 可再跑
            state, reason = STATE_MISSED, REASON_INCOMPLETE

    next_at: str | None
    jitter = 0.0
    if state == STATE_SCHEDULED:
        jitter = _jitter_for((slot.date().isoformat(), adapter.id), settings["jitter"])
        next_at = to_iso(slot + timedelta(seconds=jitter))
    elif state in (STATE_CLAIMED, STATE_NOT_OPEN):
        upcoming = status.get("period_end")  # 下一周期 / 下一批次开始后的计划时刻
        if upcoming:
            upcoming_at = _next_slot_after(adapter, parse_iso(upcoming), settings)
            jitter = (parse_iso(upcoming_at) - parse_iso(status["period_end"])).total_seconds() if upcoming_at and getattr(adapter, "remind_at_period_start", False) else 0.0
            next_at = upcoming_at
        else:
            next_at = None
    elif state in RUNNABLE_STATES:
        next_at = to_iso(now)  # 已到点 / 错过窗口：现在就该运行
    else:
        next_at = None  # 需人工处理 / 已过宽限期 / 无法判断：不给出自动运行时间
    return ToolPlan(
        tool_id=adapter.id,
        name=adapter.name,
        kind=kind,
        state=state,
        reason=reason,
        label=STATE_LABEL[state],
        scheduled_at=scheduled_iso,
        next_at=next_at,
        period_start=status["period_start"],
        period_end=status["period_end"],
        last_attempt_at=last_at,
        error_code=error_code,
        jitter_seconds=jitter,
    )


def _next_slot_after(adapter: Any, boundary: datetime, settings: dict[str, Any]) -> str | None:
    """下一周期 / 下一批次开始后的计划时刻（只做时间推算，不看那时的已领状态）。"""
    if getattr(adapter, "remind_at_period_start", False):
        slot = boundary + timedelta(minutes=settings["batch_offset_minutes"])
    else:
        at = parse_hhmm(settings["claim_per_tool"].get(adapter.id)) if settings["claim_per_tool"].get(adapter.id) else settings["claim_at"]
        if at is None:
            return None
        slot = reminder_datetime(boundary, at)  # 周期起点当天该时刻；已过则落到次日
    jitter = _jitter_for((slot.date().isoformat(), adapter.id), settings["jitter"])
    return to_iso(slot + timedelta(seconds=jitter))


def build_plan(hub: Hub, now: datetime | None = None) -> dict[str, Any]:
    """完整的调度计划（纯计算）：每个工具的状态、下次运行、补跑建议、冲突。"""
    now = now or hub.clock()
    settings = _settings(hub)
    runs = hub.store.runs(200)
    items = [plan_tool(hub, adapter, now, settings, runs) for adapter in hub.adapters()]
    runnable = [item for item in items if item.state in RUNNABLE_STATES]
    upcoming = sorted(item.next_at for item in items if item.next_at and item.state in (STATE_SCHEDULED, STATE_CLAIMED, STATE_NOT_OPEN))
    # 冲突检测：只做非阻塞试锁，拿到立刻释放；拿不到说明另一个领取进程正在运行
    probe = ClaimLock(hub.config.data_file.parent / "claim.lock")
    busy = not probe._try_acquire()
    if not busy:
        probe.__exit__()
    return {
        "now": to_iso(now),
        "timezone": os.environ.get("AI_CREDITS_TZ", "Asia/Shanghai"),
        "settings": {
            "claim_at": settings["claim_at"].strftime("%H:%M") if settings["claim_at"] else None,
            "claim_per_tool": dict(settings["claim_per_tool"]),
            "claim_jitter_seconds": settings["jitter"],
            "claim_catch_up": settings["catch_up"],
            "claim_grace_minutes": settings["grace_minutes"],
            "batch_offset_minutes": settings["batch_offset_minutes"],
        },
        "busy": busy,
        "next_run_at": to_iso(now) if runnable else (upcoming[0] if upcoming else None),
        "next_run_reason": "missed_or_due" if runnable else ("scheduled" if upcoming else "none"),
        "runnable": [item.tool_id for item in runnable],
        "items": [item.to_dict() for item in items],
        "command_preview": "python3 -m app claim --all" if runnable else None,
    }


def format_plan(plan: dict[str, Any]) -> str:
    from .core import fmt_dt  # 延迟导入避免循环

    lines = [f"调度计划 · {plan['now']}"]
    settings = plan["settings"]
    lines.append(
        f"每日领取时刻 {settings['claim_at'] or '（未设置）'}"
        + (f"（按工具覆盖：{', '.join(f'{k}={v}' for k, v in settings['claim_per_tool'].items())}）" if settings["claim_per_tool"] else "")
        + f"；批次偏移 {settings['batch_offset_minutes']:g} 分钟；抖动 0–{settings['claim_jitter_seconds']:g}s；"
        + ("补跑判定开启" if settings["claim_catch_up"] else "补跑判定关闭")
        + (f"；宽限期 {settings['claim_grace_minutes']:g} 分钟" if settings["claim_grace_minutes"] else "")
    )
    lines.append(f"下次运行：{fmt_dt(plan['next_run_at']) if plan['next_run_at'] else '（无）'}"
                 + ("（有工具错过窗口或已到点）" if plan["next_run_reason"] == "missed_or_due" else ""))
    if plan["busy"]:
        lines.append("冲突：另一个领取进程正在运行（claim.lock 被占用），现在不应再启动 claim")
    lines.append("工具          类型    状态                  本轮计划时刻       下次")
    for item in plan["items"]:
        lines.append(
            f"{item['tool_id']:<13} {item['kind']:<7} {item['label']:<20} {fmt_dt(item['scheduled_at']) if item['scheduled_at'] else '--':<18} "
            f"{fmt_dt(item['next_at']) if item['next_at'] else '--'}"
            + (f"  ← {item['error_code']}" if item["error_code"] and item["state"] != "claimed" else "")
        )
    if plan["runnable"]:
        lines.append(f"建议命令（未执行）：{plan['command_preview']} --dry-run --json   # 先只识别；确认后再去掉 --dry-run")
    lines.append("说明：本命令只做计算与预览，不会启动客户端、不会点击、不写记录。")
    return "\n".join(lines)


__all__ = [
    "REASON_GRACE",
    "REASON_INCOMPLETE",
    "REASON_MANUAL",
    "REASON_NEVER_RUN",
    "REASON_RETRYABLE",
    "REASON_RUN_BEFORE_SLOT",
    "RUNNABLE_STATES",
    "STATE_ATTENTION",
    "STATE_CLAIMED",
    "STATE_DUE",
    "STATE_EXPIRED",
    "STATE_LABEL",
    "STATE_MISSED",
    "STATE_NOT_OPEN",
    "STATE_SCHEDULED",
    "STATE_UNKNOWN",
    "ToolPlan",
    "build_plan",
    "format_plan",
    "plan_tool",
    "tool_slot",
]
