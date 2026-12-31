"""华为云码道 CodeArts 安全骨架（未注册；待登录 / 待校准；限时活动型）。

资料核查（2026-12-26；来源等级：**官方已核实**——华为云官方文档
``https://support.huaweicloud.com/offers-codeartsagent/codeartsagent_offers_0004.html``，
页面更新 2026-11-27）。以下为文档口径，**均未在客户端内实测**：
- 每日签到：个人体验版 / 轻享版 50、畅享版 / 优享版 100、尊享版 150 积分；当日领取当日有效；
- 活动时间：2026-10-27 20:00:00 至 2026-12-31 23:59:59（UTC+8），限时活动型，12-31 截止；
- 前提：须已升级为积分计费模式的个人版套餐；
- 入口：码道 IDE / 插件右上角「限时福利」→「每日领取」；
  控制台 / 桌面 / 网页左下角头像 →「活动福利」→「每日领取」；
- 本机 PATH 与 desktop 文件中未发现码道 IDE/插件（只读检查）；用户未登录 → **pending login**；
  入口未实测、无真实可领/已领样本 → **pending calibration**，不编造坐标/阈值、不盲点、不点击、单次不重试；
- 限时活动型：``activity_status()`` 只做时间窗判断（活动未开始/已结束一律停下），不代表可领或有名额。
- 本模块故意不调用 ``register()``：不进入看板/status 与 ``claim --all``（等价于 enabled=false 守卫）。
- ``claim()`` 始终安全返回 ``unknown``（待登录/待校准）：不启动 GUI、不打开网页、不点击、不重试。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .base import BaseAdapter, ClaimOutcome, ClaimStatus

SOURCE_LEVEL = "official_verified"
SOURCE_URL = "https://support.huaweicloud.com/offers-codeartsagent/codeartsagent_offers_0004.html"
SOURCE_UPDATED = "2026-11-27"

REWARD_UNIT = "积分"
# 套餐 → 每日签到积分（官方文档口径，未在客户端实测）
PLAN_REWARDS = {
    "个人体验版": 50,
    "轻享版": 50,
    "畅享版": 100,
    "优享版": 100,
    "尊享版": 150,
}
POINTS_BILLING_PLAN_REQUIRED = "须已升级为积分计费模式个人版套餐"
# 限时活动时间窗（UTC+8，含首尾）
ACTIVITY_START = "2026-10-27 20:00:00"
ACTIVITY_END = "2026-12-31 23:59:59"
ACTIVITY_TZ = ZoneInfo("Asia/Shanghai")
ACTIVITY_TYPE = "limited_time"
VALIDITY = "当日领取当日有效"
ENTRY_IDE = "码道 IDE / 插件右上角「限时福利」→「每日领取」"
ENTRY_CONSOLE = "控制台 / 桌面 / 网页左下角头像 →「活动福利」→「每日领取」"
ENTRY_UNTESTED = True
LOCAL_CHECK_DATE = "2026-12-26"
LOCAL_CLIENT_FOUND = False
AUTO_CLAIM_REGISTERED = False

ACTIVITY_UPCOMING = "upcoming"
ACTIVITY_ACTIVE = "active"
ACTIVITY_ENDED = "ended"

ACTION_CLICK_ONCE = "click_once"
ACTION_WOULD_CLAIM = "would_claim"
ACTION_STOP_NO_RETRY = "stop_no_retry"
ACTION_STOP_UNKNOWN = "stop_unknown"
ACTION_STOP_ALREADY_CLAIMED = "stop_already_claimed"
ACTION_STOP_NEED_LOGIN = "stop_need_login"
ACTION_STOP_NEED_CAPTCHA = "stop_need_captcha"
ACTION_STOP_ACTIVITY_CLOSED = "stop_activity_closed"
ACTION_STOP_PLAN_INELIGIBLE = "stop_plan_ineligible"


def _to_utc8(now: datetime) -> datetime:
    if now.tzinfo is None:
        return now.replace(tzinfo=ACTIVITY_TZ)
    return now.astimezone(ACTIVITY_TZ)


def reward_for_plan(plan: str | None) -> int | None:
    """套餐名 → 每日签到积分；未登录/套餐未知（空或不在表内）返回 None，不猜测。"""
    if not plan:
        return None
    return PLAN_REWARDS.get(str(plan).strip())


def activity_status(now: datetime | None = None) -> dict[str, Any]:
    """限时活动时间窗（UTC+8，含首尾秒）：仅时间判断，不代表一定可领/有名额。"""
    moment = _to_utc8(now) if now is not None else datetime.now(ACTIVITY_TZ)
    start = _to_utc8(datetime.strptime(ACTIVITY_START, "%Y-%m-%d %H:%M:%S"))
    end = _to_utc8(datetime.strptime(ACTIVITY_END, "%Y-%m-%d %H:%M:%S"))
    if moment < start:
        status, active = ACTIVITY_UPCOMING, False
    elif moment >= end + timedelta(seconds=1):
        status, active = ACTIVITY_ENDED, False
    else:
        status, active = ACTIVITY_ACTIVE, True
    return {
        "timezone": "Asia/Shanghai (UTC+8)",
        "activity_type": ACTIVITY_TYPE,
        "status": status,
        "active": active,
        "now": moment.isoformat(),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "seconds_until_end": max(0, int((end - moment).total_seconds()) + 1),
    }


def claim_valid_until(claimed_at: datetime) -> datetime:
    """当日领取当日有效：返回领取当日 23:59:59（UTC+8）。"""
    moment = _to_utc8(claimed_at)
    return moment.replace(hour=23, minute=59, second=59, microsecond=0)


def plan_action(
    state: str,
    *,
    dry_run: bool = False,
    already_clicked: bool = False,
    pending_login: bool = True,
    calibrated: bool = False,
    activity_active: bool = False,
    plan_eligible: bool = False,
) -> str:
    """纯函数状态机：pending login/登录/验证码/unknown 一律停下；未校准绝不盲点；单次不重试。

    限时活动型额外守卫：活动未开始/已结束（``activity_active=False``）或套餐不满足
    （未升级积分计费模式个人版套餐 / 套餐未知，``plan_eligible=False``）即使识别为可领也停下。
    """
    if already_clicked:
        return ACTION_STOP_NO_RETRY
    if state == "need_captcha":
        return ACTION_STOP_NEED_CAPTCHA
    if state == "need_login" or pending_login:
        return ACTION_STOP_NEED_LOGIN
    if not activity_active:
        return ACTION_STOP_ACTIVITY_CLOSED
    if not plan_eligible:
        return ACTION_STOP_PLAN_INELIGIBLE
    if state == "claimed":
        return ACTION_STOP_ALREADY_CLAIMED
    if state == "claimable" and calibrated:
        return ACTION_WOULD_CLAIM if dry_run else ACTION_CLICK_ONCE
    return ACTION_STOP_UNKNOWN


class CodeartsAdapter(BaseAdapter):
    id = "codearts"
    auto_claim_level = "unsupported"  # 骨架：claim() 恒返回 unknown，不启动 GUI、不点击
    auto_claim_note = "未注册骨架：待登录 / 待校准；入口为官方文档口径，客户端内未实测（2026-12-26 核查）"
    name = "华为云码道 CodeArts"
    order = 80
    # 按套餐 50/100/150 积分/日；此处取最低档仅作元数据展示，未注册不进入看板汇总
    daily_amount = 50
    refresh_time = None
    # 框架按“领取时刻 + N 天”估算到期；官方口径是“当日领取当日有效”（精确值见 claim_valid_until），1 天仅为最接近的近似
    expiry_days = 1
    website = SOURCE_URL
    claim_steps = (
        "登录华为云账号并确认已升级为积分计费模式的个人版套餐（本骨架不登录、不升级；当前 pending login）",
        "入口一：码道 IDE / 插件右上角「限时福利」→「每日领取」；入口二：控制台 / 桌面 / 网页左下角头像 →「活动福利」→「每日领取」（文档口径，未在客户端实测）",
        "按套餐领取：个人体验版 / 轻享版 50、畅享版 / 优享版 100、尊享版 150 积分；当日领取当日有效",
        "活动时间 2026-10-27 20:00:00 至 2026-12-31 23:59:59（UTC+8）：限时活动、12-31 截止，活动结束后入口可能失效",
        "签到入口未实测、无真实可领/已领样本 → 待校准、默认 unknown，不盲点、不点击、不重试",
    )
    notes = (
        "安全骨架（未注册）：来源等级 官方已核实（华为云文档，更新 2026-11-27）——每日签到 个人体验版/轻享版 50、"
        "畅享版/优享版 100、尊享版 150 积分，当日领取当日有效；限时活动 2026-10-27 20:00 至 2026-12-31 23:59:59（UTC+8）；"
        "须已升级积分计费模式个人版套餐；入口 码道 IDE/插件右上角「限时福利」→「每日领取」或 左下角头像→「活动福利」→「每日领取」。"
        "用户未登录（pending login）、本机未装客户端、入口未实测、无真实样本 → pending calibration/默认 unknown，"
        "不启动 GUI、不打开网页、不点击、不重试。不注册进自动领取。"
    )
    launch_hints = {
        "darwin": "码道 IDE/插件或网页控制台的 macOS 支持情况未核实；入口（文档口径）：左下角头像 →「活动福利」→「每日领取」（待登录实测）",
        "win32": "码道 IDE/插件或网页控制台的 Windows 支持情况未核实；入口（文档口径）：右上角「限时福利」→「每日领取」或 左下角头像 →「活动福利」→「每日领取」（待登录实测）",
        "linux": f"本机 PATH 与 desktop 文件未发现码道 IDE/插件（{LOCAL_CHECK_DATE} 只读检查）；Linux 支持情况未核实；可人工打开网页控制台：左下角头像 →「活动福利」→「每日领取」",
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
        activity = activity_status()
        action = plan_action(
            state,
            dry_run=dry_run,
            already_clicked=False,
            pending_login=True,
            calibrated=False,
            activity_active=activity["active"],
            plan_eligible=False,
        )
        detail = {
            "adapter": self.id,
            "dry_run": bool(dry_run),
            "calibrated": False,
            "pending_calibration": True,
            "pending_login": True,
            "entry_untested": ENTRY_UNTESTED,
            "registered": AUTO_CLAIM_REGISTERED,
            "source_level": SOURCE_LEVEL,
            "source_url": SOURCE_URL,
            "source_updated": SOURCE_UPDATED,
            "unit": REWARD_UNIT,
            "plan_rewards": dict(PLAN_REWARDS),
            "plan": None,
            "plan_eligible": False,
            "activity_type": ACTIVITY_TYPE,
            "activity_window": activity,
            "validity": VALIDITY,
            "local_client_found": LOCAL_CLIENT_FOUND,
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
            "华为云码道 CodeArts 安全骨架：官方文档已核实每日签到（按套餐 50/100/150 积分、当日有效；限时活动至 2026-12-31 23:59:59 UTC+8），"
            "但当前 pending login、本机未装客户端、入口未实测（待校准）→ 保持 unknown，已停止且未启动 GUI、未打开网页、未点击、不重试",
            detail,
        )


__all__ = [
    "ACTION_CLICK_ONCE",
    "ACTION_STOP_ACTIVITY_CLOSED",
    "ACTION_STOP_ALREADY_CLAIMED",
    "ACTION_STOP_NEED_CAPTCHA",
    "ACTION_STOP_NEED_LOGIN",
    "ACTION_STOP_NO_RETRY",
    "ACTION_STOP_PLAN_INELIGIBLE",
    "ACTION_STOP_UNKNOWN",
    "ACTION_WOULD_CLAIM",
    "ACTIVITY_ACTIVE",
    "ACTIVITY_END",
    "ACTIVITY_ENDED",
    "ACTIVITY_START",
    "ACTIVITY_TZ",
    "ACTIVITY_TYPE",
    "ACTIVITY_UPCOMING",
    "AUTO_CLAIM_REGISTERED",
    "CodeartsAdapter",
    "ENTRY_CONSOLE",
    "ENTRY_IDE",
    "ENTRY_UNTESTED",
    "LOCAL_CHECK_DATE",
    "LOCAL_CLIENT_FOUND",
    "PLAN_REWARDS",
    "POINTS_BILLING_PLAN_REQUIRED",
    "REWARD_UNIT",
    "SOURCE_LEVEL",
    "SOURCE_UPDATED",
    "SOURCE_URL",
    "VALIDITY",
    "activity_status",
    "claim_valid_until",
    "plan_action",
    "reward_for_plan",
]
