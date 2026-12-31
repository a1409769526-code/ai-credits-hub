"""领域核心（纯函数，无 IO）：时间解析、刷新周期、提醒时间、工具状态。

所有时间均为本机本地时间（naive datetime）。某个工具的“领取周期”指从最近一次
刷新时刻到下一次刷新时刻的区间；“本轮已领”即该区间内存在领取记录。
"""
from __future__ import annotations

import os
import unicodedata
from zoneinfo import ZoneInfo
from datetime import datetime, time, timedelta
from typing import Any

ISO_FORMAT = "%Y-%m-%dT%H:%M:%S"
DISPLAY_FORMAT = "%Y-%m-%d %H:%M"


def local_zone() -> ZoneInfo | None:
    """看板使用的本地时区（环境变量 ``AI_CREDITS_TZ``，默认 Asia/Shanghai）；无效时区名返回 None。"""
    tz_name = os.environ.get("AI_CREDITS_TZ", "Asia/Shanghai")
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return None


def now_local() -> datetime:
    """本机本地时间（去掉微秒，便于存储与比较）。"""
    zone = local_zone()
    try:
        if zone is not None:
            return datetime.now(zone).replace(tzinfo=None, microsecond=0)
    except Exception:
        pass
    return datetime.now().replace(microsecond=0)


def to_iso(dt: datetime) -> str:
    return dt.strftime(ISO_FORMAT)


def parse_iso(value: str) -> datetime:
    return datetime.strptime(value, ISO_FORMAT)


def fmt_dt(value: datetime | str | None) -> str:
    if value is None:
        return "--"
    dt = parse_iso(value) if isinstance(value, str) else value
    return dt.strftime(DISPLAY_FORMAT)


def parse_hhmm(value: Any) -> time | None:
    """解析 "HH:MM"（也接受 "HH:MM:SS"）；空值返回 None，格式错误抛 ValueError。"""
    if value is None or isinstance(value, time):
        return value
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    raise ValueError(f"时间格式应为 HH:MM，实际为 {value!r}")


def hhmm(value: time | None) -> str | None:
    return value.strftime("%H:%M") if value is not None else None


def period_bounds(now: datetime, refresh: time) -> tuple[datetime, datetime]:
    """当前领取周期的 [起点, 终点)：最近一次刷新时刻 → 下一次刷新时刻。"""
    start = datetime.combine(now.date(), refresh)
    if now < start:
        start -= timedelta(days=1)
    return start, start + timedelta(days=1)


def reminder_datetime(period_start: datetime, remind_at: time) -> datetime:
    """周期内第一次到达提醒时刻（wall-clock）的时间。"""
    candidate = datetime.combine(period_start.date(), remind_at)
    if candidate < period_start:
        candidate += timedelta(days=1)
    return candidate


def humanize_delta(seconds: float) -> str:
    seconds = int(seconds)
    if seconds == 0:
        return "刚刚"
    sign = "-" if seconds < 0 else ""
    seconds = abs(seconds)
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{sign}{days} 天 {hours} 小时"
    if hours:
        return f"{sign}{hours} 小时 {minutes} 分"
    if minutes:
        return f"{sign}{minutes} 分钟"
    return "不到 1 分钟"


def display_width(text: str) -> int:
    """终端显示宽度：东亚全角字符按 2 列计，用于 CLI 表格对齐。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def pad(text: str, width: int) -> str:
    return text + " " * max(0, width - display_width(text))


def _claim_records(tool_data: dict[str, Any]) -> list[dict[str, Any]]:
    """解析并按时间排序领取记录；无法解析的记录直接忽略。"""
    records = []
    for record in tool_data.get("claims") or []:
        if not isinstance(record, dict):
            continue
        try:
            when = parse_iso(str(record.get("claimed_at")))
        except (TypeError, ValueError):
            continue
        records.append({**record, "_when": when})
    records.sort(key=lambda r: r["_when"])
    return records


def has_claim_period(adapter: Any) -> bool:
    """适配器是否自定义了领取周期（批次型活动，如 ZCode Weekend Build）；否则按每日刷新周期。"""
    return callable(getattr(adapter, "claim_period", None))


def build_status(
    adapter: Any,
    tool_data: dict[str, Any],
    *,
    now: datetime,
    default_refresh: Any,
    tool_cfg: dict[str, Any],
) -> dict[str, Any]:
    """把适配器元数据、领取记录、余额和配置合并成看板/CLI 使用的状态字典。

    领取周期默认是“最近一次刷新时刻 → 下一次刷新时刻”的每日区间；批次型适配器可通过
    ``adapter.claim_period(now) -> (start, end)`` 自定义周期（本机本地时间），此时“本轮已领”
    指当前批次区间内存在领取记录。可选的 ``adapter.window_open(now) -> bool`` 表示当前是否处于
    可领取时段（关闭时看板显示“未开放”，提醒与自动领取都不触发）。
    """
    refresh = parse_hhmm(adapter.refresh_time) or parse_hhmm(default_refresh) or time(0, 0)
    period_fn = getattr(adapter, "claim_period", None)
    if callable(period_fn):
        start, end = period_fn(now)
    else:
        start, end = period_bounds(now, refresh)

    records = _claim_records(tool_data)
    current = [r for r in records if r["_when"] >= start]
    claimed = bool(current)
    first = current[0] if current else None
    last = records[-1] if records else None

    window_fn = getattr(adapter, "window_open", None)
    window_open = bool(window_fn(now)) if callable(window_fn) else None

    expiry_days = tool_cfg.get("expiry_days") or getattr(adapter, "expiry_days", None)
    # 到期估算基于“最近一次不晚于现在的领取记录”：日切后上一轮领的积分仍然有效，倒计时不应消失
    latest = max((r for r in records if r["_when"] <= now), key=lambda r: r["_when"], default=None)
    expires_at = latest["_when"] + timedelta(days=float(expiry_days)) if (latest and expiry_days) else None

    balance = tool_data.get("balance") if isinstance(tool_data.get("balance"), dict) else None
    command = str(tool_cfg.get("launch_command") or "").strip()
    url = str(tool_cfg.get("launch_url") or "").strip()
    attention = tool_data.get("attention") if isinstance(tool_data.get("attention"), dict) else None

    return {
        "id": adapter.id,
        "name": adapter.name,
        "notes": getattr(adapter, "notes", ""),
        "daily_amount": adapter.daily_amount,
        "amount_label": getattr(adapter, "amount_label", "") or "",
        "amount_short": getattr(adapter, "amount_short", "") or "",
        "refresh_label": getattr(adapter, "refresh_label", "") or "",
        "period_kind": "batch" if callable(period_fn) else "daily",
        "window_open": window_open,
        "refresh_time": adapter.refresh_time,
        "refresh_time_known": parse_hhmm(adapter.refresh_time) is not None,
        "effective_refresh_time": hhmm(refresh),
        "claimed": claimed,
        "claimed_today_at": to_iso(first["_when"]) if first else None,
        "claimed_source": first.get("source") if first else None,
        "last_claim_at": to_iso(last["_when"]) if last else None,
        "period_start": to_iso(start),
        "period_end": to_iso(end),
        "next_refresh_at": to_iso(end),
        # 未领取且处于可领取时段（或无时段概念）→ 现在可领；否则等下一周期开始
        "next_claim_at": to_iso(end if (claimed or window_open is False) else now),
        "seconds_to_refresh": int((end - now).total_seconds()),
        "balance": balance.get("amount") if balance else None,
        "balance_updated_at": balance.get("updated_at") if balance else None,
        # 余额来源与可信度：manual = 用户手动录入（工具从未核验）；unit 来自录入值，否则用适配器声明的单位
        "balance_source": (balance.get("source") or "manual") if balance else None,
        "balance_unit": (balance.get("unit") or getattr(adapter, "balance_unit", None) or "积分") if balance else None,
        "balance_verified": bool(balance.get("verified")) if balance else False,
        "expiry_days": expiry_days,
        "expires_at": to_iso(expires_at) if expires_at else None,
        "seconds_to_expire": int((expires_at - now).total_seconds()) if expires_at else None,
        "claim_steps": list(adapter.claim_steps),
        "launch_configured": bool(command or url),
        "launch_command": command,
        "launch_url": url,
        "launch_hints": dict(getattr(adapter, "launch_hints", None) or {}),
        "attention": attention,
        "enabled": bool(tool_cfg.get("enabled", True)),
    }
