"""AiPy Pro 爱派 Trustoken 安全骨架（未注册；待登录 / 待校准；来源未核实；Linux 通用版未确认）。

资料核查（2026-12-26；来源等级：**社区来源，官方未核到**——GitHub ai-checkin 2026-10 实测转述）：
- 入口：Windows 客户端「我的」页面签到入口；
- 开放时段：每日 8:00-22:00（时区未核实，按 Asia/Shanghai 计算）；
- 奖励：灵石；免费版每日 100 灵石（对应 500000 额度，5000 额度 = 1 灵石）；
- 平台：Win / macOS / 信创；Linux 通用版未确认；
- 本机 PATH 中未发现 AiPy 客户端（只读 ``command -v`` 检查）；用户未登录 → pending login + pending calibration；
  无真实可领/已领样本，不编造坐标/阈值、不盲点、不点击、单次不重试；
- **明确禁止离线读取客户端 SQLite 等本地数据文件来提取 token/凭证的做法**（社区脚本的常见手段）：
  本项目只走界面识别，不读取、不复制任何客户端本地数据 / cookie / token。
- 本模块故意不调用 ``register()``：不进入看板/status 与 ``claim --all``（等价于 enabled=false 守卫）。
- ``claim()`` 始终安全返回 ``unknown``（待登录/待校准）：不启动 GUI、不打开网页、不点击、不重试。
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ..launcher import platform_key
from .base import BaseAdapter, ClaimOutcome, ClaimStatus

SOURCE_LEVEL = "community_unverified"
OFFICIAL_VERIFIED = False
SOURCE_NOTE = "社区来源（GitHub ai-checkin 2026-10 实测转述），官方未核到"

REWARD_UNIT = "灵石"
FREE_DAILY_LINGSHI = 100
QUOTA_PER_LINGSHI = 5000  # 5000 额度 = 1 灵石
FREE_DAILY_QUOTA = 500_000
# 签到开放时段（时区未核实，按 Asia/Shanghai 计算；[08:00, 22:00)）
CHECKIN_WINDOW_START = "08:00"
CHECKIN_WINDOW_END = "22:00"
WINDOW_TZ = ZoneInfo("Asia/Shanghai")
ENTRY = "Windows 客户端「我的」页面签到入口"
PLATFORMS_REPORTED = ("Windows", "macOS", "信创")
LINUX_GENERIC_CONFIRMED = False
TOKEN_EXTRACTION_PROHIBITED = True
ENTRY_UNTESTED = True
LOCAL_CHECK_DATE = "2026-12-26"
LOCAL_CLIENT_FOUND = False
AUTO_CLAIM_REGISTERED = False

ACTION_CLICK_ONCE = "click_once"
ACTION_WOULD_CLAIM = "would_claim"
ACTION_STOP_NO_RETRY = "stop_no_retry"
ACTION_STOP_UNKNOWN = "stop_unknown"
ACTION_STOP_ALREADY_CLAIMED = "stop_already_claimed"
ACTION_STOP_NEED_LOGIN = "stop_need_login"
ACTION_STOP_NEED_CAPTCHA = "stop_need_captcha"
ACTION_STOP_WINDOW_CLOSED = "stop_window_closed"
ACTION_STOP_PLATFORM_UNCONFIRMED = "stop_platform_unconfirmed"


def quota_to_lingstones(quota: int | float) -> float:
    """额度 → 灵石（社区口径：5000 额度 = 1 灵石）；负数/非有限/非数字抛 ValueError，不猜测。"""
    if isinstance(quota, bool) or not isinstance(quota, (int, float)) or not math.isfinite(quota) or quota < 0:
        raise ValueError("额度必须是不小于 0 的数字")
    return quota / QUOTA_PER_LINGSHI


def _to_utc8(now: datetime) -> datetime:
    if now.tzinfo is None:
        return now.replace(tzinfo=WINDOW_TZ)
    return now.astimezone(WINDOW_TZ)


def checkin_window_status(now: datetime | None = None) -> dict[str, Any]:
    """签到开放时段 [08:00, 22:00)（按 Asia/Shanghai 计算，时区未核实）；仅时间判断，不代表可领。"""
    moment = _to_utc8(now) if now is not None else datetime.now(WINDOW_TZ)
    start = datetime.strptime(CHECKIN_WINDOW_START, "%H:%M").time()
    end = datetime.strptime(CHECKIN_WINDOW_END, "%H:%M").time()
    return {
        "timezone": "Asia/Shanghai (UTC+8)，时区未核实",
        "start": CHECKIN_WINDOW_START,
        "end": CHECKIN_WINDOW_END,
        "end_inclusive": False,
        "now": moment.isoformat(),
        "open": start <= moment.time() < end,
    }


def checkin_window_open(now: datetime | None = None) -> bool:
    """当前（或给定时刻）是否在签到开放时段内。"""
    return bool(checkin_window_status(now)["open"])


def entry_reported_on(platform: str | None) -> bool:
    """社区实测仅覆盖 Windows 客户端「我的」页面；macOS/信创只报告有客户端，Linux 通用版未确认。"""
    return platform == "win32"


def plan_action(
    state: str,
    *,
    dry_run: bool = False,
    already_clicked: bool = False,
    pending_login: bool = True,
    calibrated: bool = False,
    window_open: bool = False,
    platform_confirmed: bool = False,
) -> str:
    """纯函数状态机：pending login/登录/验证码/unknown 一律停下；未校准绝不盲点；单次不重试。

    额外守卫：签到时段未开放（``window_open=False``）即使识别为可领也停下；当前平台入口未确认
    （``platform_confirmed=False``，如通用 Linux）时，即使已校准且识别为可领也不点击。
    """
    if already_clicked:
        return ACTION_STOP_NO_RETRY
    if state == "need_captcha":
        return ACTION_STOP_NEED_CAPTCHA
    if state == "need_login" or pending_login:
        return ACTION_STOP_NEED_LOGIN
    if not window_open:
        return ACTION_STOP_WINDOW_CLOSED
    if state == "claimed":
        return ACTION_STOP_ALREADY_CLAIMED
    if state == "claimable" and calibrated:
        if not platform_confirmed:
            return ACTION_STOP_PLATFORM_UNCONFIRMED
        return ACTION_WOULD_CLAIM if dry_run else ACTION_CLICK_ONCE
    return ACTION_STOP_UNKNOWN


class AipyAdapter(BaseAdapter):
    id = "aipy"
    auto_claim_level = "unsupported"  # 骨架：claim() 恒返回 unknown，不启动 GUI、不点击
    auto_claim_note = "未注册骨架：待登录 / 待校准；规则为社区来源，未核实（2026-12-26 核查）"
    name = "AiPy Pro 爱派"
    order = 100
    # 免费版每日 100 灵石（社区口径、官方未核到）；单位是灵石而非积分；未注册，不进入看板汇总
    daily_amount = FREE_DAILY_LINGSHI
    # 每日签到（8:00-22:00 开放）；日切时刻未核实 → 使用 default_refresh_time
    refresh_time = None
    # 来源未给出灵石/额度有效期 → 未知
    expiry_days = None
    claim_steps = (
        "安装并登录 AiPy Pro 爱派客户端（本骨架不安装、不登录；当前 pending login）",
        "入口（社区来源，官方未核到）：Windows 客户端「我的」页面 → 签到",
        "签到开放时段：每日 8:00-22:00（时区未核实，按 UTC+8 计算）；时段外不开放",
        "奖励为灵石：免费版每日 100 灵石（对应 500000 额度，5000 额度 = 1 灵石）",
        "平台：Win / macOS / 信创；Linux 通用版未确认（本机为 Linux，入口未确认）",
        "只走界面识别：不读取客户端 SQLite 等本地数据、不提取 token/cookie；入口未实测、无真实样本 → 待校准、默认 unknown，不点击、不重试",
    )
    notes = (
        "安全骨架（未注册）：来源等级 社区来源、官方未核到（GitHub ai-checkin 2026-10 实测转述）——"
        "Windows 客户端「我的」页面签到；每日 8:00-22:00 开放（时区未核实）；奖励灵石，免费版每日 100 灵石"
        "（500000 额度，5000 额度=1 灵石）；Win/macOS/信创，Linux 通用版未确认。"
        "用户未登录（pending login）、本机未装客户端、入口未实测、无真实样本 → pending calibration/默认 unknown，"
        "不启动 GUI、不打开网页、不点击、不重试。明确禁止离线读 SQLite 提取 token：本项目只走界面识别。不注册进自动领取。"
    )
    launch_hints = {
        "darwin": "AiPy Pro 爱派 macOS 客户端（社区称有 macOS 版，入口未核实）",
        "win32": "AiPy Pro 爱派 Windows 客户端：「我的」页面签到入口（社区 2026-10 实测转述，官方未核到）",
        "linux": f"本机 PATH 中未发现 AiPy 客户端（{LOCAL_CHECK_DATE} 只读检查）；Linux 通用版未确认（信创版属特定发行版构建）",
    }

    def claim(
        self,
        *,
        dry_run: bool = False,
        tool_config: dict[str, Any] | None = None,
        screenshot_dir: Any = None,
    ) -> ClaimOutcome:
        """安全骨架：始终返回 unknown（待登录/待校准），不启动 GUI、不打开网页、不点击、不重试。"""
        state = "unknown"
        window = checkin_window_status()
        platform = platform_key()
        action = plan_action(
            state,
            dry_run=dry_run,
            already_clicked=False,
            pending_login=True,
            calibrated=False,
            window_open=window["open"],
            platform_confirmed=entry_reported_on(platform),
        )
        detail = {
            "adapter": self.id,
            "dry_run": bool(dry_run),
            "calibrated": False,
            "pending_calibration": True,
            "pending_login": True,
            "pending_install": not LOCAL_CLIENT_FOUND,
            "client_installed_locally": LOCAL_CLIENT_FOUND,
            "entry_untested": ENTRY_UNTESTED,
            "registered": AUTO_CLAIM_REGISTERED,
            "source_level": SOURCE_LEVEL,
            "source_verified": OFFICIAL_VERIFIED,
            "source_note": SOURCE_NOTE,
            "unit": REWARD_UNIT,
            "free_daily_lingshi": FREE_DAILY_LINGSHI,
            "quota_per_lingshi": QUOTA_PER_LINGSHI,
            "free_daily_quota": FREE_DAILY_QUOTA,
            "checkin_window": window,
            "entry": ENTRY,
            "platforms_reported": list(PLATFORMS_REPORTED),
            "linux_generic_confirmed": LINUX_GENERIC_CONFIRMED,
            "platform": platform,
            "platform_entry_confirmed": entry_reported_on(platform),
            "token_extraction_prohibited": TOKEN_EXTRACTION_PROHIBITED,
            "method_policy": "ui_recognition_only",
            "local_check_date": LOCAL_CHECK_DATE,
            "recognized": state,
            "method": "skeleton",
            "screenshots": [],
            "actions": [],
            "clicked": False,
            "attempts": 1,
            "planned_action": action,
        }
        return ClaimOutcome(
            ClaimStatus.UNKNOWN,
            "AiPy Pro 爱派 Trustoken 安全骨架：社区口径 Windows 客户端「我的」页面签到（每日 8:00-22:00，免费版 100 灵石，"
            "官方未核到），当前 pending login、本机未装客户端、Linux 通用版未确认、入口未实测（待校准）→ 保持 unknown，"
            "已停止且未启动 GUI、未打开网页、未点击、不重试；只走界面识别，不读取本地 SQLite/token",
            detail,
        )


__all__ = [
    "ACTION_CLICK_ONCE",
    "ACTION_STOP_ALREADY_CLAIMED",
    "ACTION_STOP_NEED_CAPTCHA",
    "ACTION_STOP_NEED_LOGIN",
    "ACTION_STOP_NO_RETRY",
    "ACTION_STOP_PLATFORM_UNCONFIRMED",
    "ACTION_STOP_UNKNOWN",
    "ACTION_STOP_WINDOW_CLOSED",
    "ACTION_WOULD_CLAIM",
    "AUTO_CLAIM_REGISTERED",
    "AipyAdapter",
    "CHECKIN_WINDOW_END",
    "CHECKIN_WINDOW_START",
    "ENTRY",
    "ENTRY_UNTESTED",
    "FREE_DAILY_LINGSHI",
    "FREE_DAILY_QUOTA",
    "LINUX_GENERIC_CONFIRMED",
    "LOCAL_CHECK_DATE",
    "LOCAL_CLIENT_FOUND",
    "OFFICIAL_VERIFIED",
    "PLATFORMS_REPORTED",
    "QUOTA_PER_LINGSHI",
    "REWARD_UNIT",
    "SOURCE_LEVEL",
    "SOURCE_NOTE",
    "TOKEN_EXTRACTION_PROHIBITED",
    "WINDOW_TZ",
    "checkin_window_open",
    "checkin_window_status",
    "entry_reported_on",
    "plan_action",
    "quota_to_lingstones",
]
