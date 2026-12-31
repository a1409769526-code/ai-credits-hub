"""MiniMax Code 安全骨架（未注册；待登录 / 待安装 / 待校准；来源未核实）。

资料核查（2026-12-26；来源等级：**社区/汇总一致，官方未直接核实**——以下数值与入口均为社区转述，
本项目未在官方渠道独立核实，使用前需自行确认）：
- 每日签到：基础 400 积分；连续第 4 / 7 天各 1000；7 天一轮、周累计 4000；积分 30 天有效；仅限 MiniMax Code；
- 入口（社区转述，未核实）：客户端「每日签到」面板 / 用量页；CLI ``/checkin``
  （社区转述官方更新日志 v3.0.58 / v3.0.20，未独立核实）；国内版 / 国际版差异未核实；
- 本机 PATH 中未发现 MiniMax Code CLI（只读 ``command -v`` 检查）；用户未登录 → pending login + pending calibration；
  无真实可领/已领样本，不编造坐标/阈值、不盲点、不点击、单次不重试，**不执行任何 CLI 命令**；
- 口径说明：来源同时给出「基础 400、第 4/7 天各 1000」与「周累计 4000」。仅当第 4/7 天的 1000 是
  当日总额（替代当日 400，而非额外加赠）时周累计才等于 400×5+1000×2=4000；若为额外加赠则应为 4800，
  与来源不一致。本模块按周累计 4000 的口径建表（``reward_for_streak_day`` / ``cycle_rewards``），
  该歧义待官方核实。
- 本模块故意不调用 ``register()``：不进入看板/status 与 ``claim --all``（等价于 enabled=false 守卫）。
- ``claim()`` 始终安全返回 ``unknown``（待登录/待校准）：不启动 GUI/CLI、不打开网页、不点击、不重试。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from .base import BaseAdapter, ClaimOutcome, ClaimStatus

SOURCE_LEVEL = "community_unverified"
OFFICIAL_VERIFIED = False
SOURCE_NOTE = "社区/汇总一致，官方未直接核实"

BASE_DAILY_REWARD = 400
CYCLE_DAYS = 7
STREAK_REWARD_DAYS = (4, 7)
STREAK_DAY_REWARD = 1000
CYCLE_TOTAL_REWARD = 4000
EXPIRY_DAYS = 30
SCOPE = "仅限 MiniMax Code"
ENTRY_CLIENT = "客户端「每日签到」面板 / 用量页（社区转述，未核实）"
ENTRY_CLI = "/checkin（社区转述官方更新日志 v3.0.58 / v3.0.20，未独立核实）"
CLI_CHANGELOG_VERSIONS_RELAYED = ("v3.0.58", "v3.0.20")
EDITION_DIFF_VERIFIED = False
ENTRY_UNTESTED = True
LOCAL_CHECK_DATE = "2026-12-26"
LOCAL_CLI_FOUND = False
AUTO_CLAIM_REGISTERED = False

ACTION_CLICK_ONCE = "click_once"
ACTION_WOULD_CLAIM = "would_claim"
ACTION_STOP_NO_RETRY = "stop_no_retry"
ACTION_STOP_UNKNOWN = "stop_unknown"
ACTION_STOP_ALREADY_CLAIMED = "stop_already_claimed"
ACTION_STOP_NEED_LOGIN = "stop_need_login"
ACTION_STOP_NEED_CAPTCHA = "stop_need_captcha"
ACTION_STOP_EDITION_UNCONFIRMED = "stop_edition_unconfirmed"


def reward_for_streak_day(day: int | None) -> int | None:
    """连续签到第 day 天（1..7）的当日积分；无效天数返回 None，不猜测。"""
    if isinstance(day, bool) or not isinstance(day, int) or not 1 <= day <= CYCLE_DAYS:
        return None
    return STREAK_DAY_REWARD if day in STREAK_REWARD_DAYS else BASE_DAILY_REWARD


def cycle_rewards() -> tuple[int, ...]:
    """一个 7 天周期内第 1..7 天的当日积分（合计应等于 CYCLE_TOTAL_REWARD）。"""
    return tuple(reward_for_streak_day(day) for day in range(1, CYCLE_DAYS + 1))


def claim_valid_until(claimed_at: datetime) -> datetime:
    """积分 30 天有效（社区口径，未核实）：领取时刻 + 30 天。"""
    return claimed_at + timedelta(days=EXPIRY_DAYS)


def plan_action(
    state: str,
    *,
    dry_run: bool = False,
    already_clicked: bool = False,
    pending_login: bool = True,
    calibrated: bool = False,
    edition_confirmed: bool = False,
) -> str:
    """纯函数状态机：pending login/登录/验证码/unknown 一律停下；未校准绝不盲点；单次不重试。

    国内版 / 国际版差异未核实：``edition_confirmed=False`` 时即使已校准且识别为可领也不点击
    （``stop_edition_unconfirmed``），避免用国际版校准结果去点国内版界面。
    """
    if already_clicked:
        return ACTION_STOP_NO_RETRY
    if state == "need_captcha":
        return ACTION_STOP_NEED_CAPTCHA
    if state == "need_login" or pending_login:
        return ACTION_STOP_NEED_LOGIN
    if state == "claimed":
        return ACTION_STOP_ALREADY_CLAIMED
    if state == "claimable" and calibrated:
        if not edition_confirmed:
            return ACTION_STOP_EDITION_UNCONFIRMED
        return ACTION_WOULD_CLAIM if dry_run else ACTION_CLICK_ONCE
    return ACTION_STOP_UNKNOWN


class MiniMaxCodeAdapter(BaseAdapter):
    id = "minimax-code"
    auto_claim_level = "unsupported"  # 骨架：claim() 恒返回 unknown，不启动 GUI/CLI、不点击
    auto_claim_note = "未注册骨架：待登录 / 待安装 / 待校准；规则与入口为社区转述，未核实（2026-12-26 核查）"
    name = "MiniMax Code"
    order = 90
    # 基础每日 400（社区口径、官方未核实）；连续第 4/7 天 1000；未注册，不进入看板汇总
    daily_amount = BASE_DAILY_REWARD
    # 每日签到；日切时刻未核实 → 使用 default_refresh_time
    refresh_time = None
    expiry_days = EXPIRY_DAYS
    claim_steps = (
        "安装并登录 MiniMax Code（本骨架不安装、不登录、不执行任何 CLI 命令；当前 pending login）",
        "入口（社区转述，未核实）：客户端「每日签到」面板 / 用量页；CLI /checkin（社区转述官方更新日志 v3.0.58 / v3.0.20，未独立核实）",
        "每日签到基础 400 积分；连续第 4 / 7 天 1000；7 天一轮、周累计 4000；积分 30 天有效；仅限 MiniMax Code",
        "国内版 / 国际版差异未核实：入口与数值以当前客户端实际显示为准",
        "签到入口未实测、无真实可领/已领样本 → 待校准、默认 unknown，不盲点、不点击、不重试",
    )
    notes = (
        "安全骨架（未注册）：来源等级 社区/汇总一致、官方未直接核实——每日签到基础 400、连续第 4/7 天 1000、"
        "7 天一轮周累计 4000、积分 30 天有效、仅限 MiniMax Code；入口 客户端「每日签到」面板/用量页，"
        "CLI /checkin 为社区转述官方更新日志 v3.0.58/v3.0.20（未独立核实）；国内/国际版差异未核实。"
        "用户未登录（pending login）、本机未发现 CLI（pending install）、入口未实测、无真实样本 → pending calibration/"
        "默认 unknown，不启动 GUI/CLI、不打开网页、不点击、不重试。不注册进自动领取。"
    )
    launch_hints = {
        "darwin": "MiniMax Code 客户端（macOS 版本与入口未核实）；社区口径入口：「每日签到」面板 / 用量页",
        "win32": "MiniMax Code 客户端（Windows 版本与入口未核实）；社区口径入口：「每日签到」面板 / 用量页",
        "linux": f"本机 PATH 中未发现 MiniMax Code CLI（{LOCAL_CHECK_DATE} 只读 command -v 检查）；Linux 客户端与 CLI /checkin 未核实",
    }

    def claim(
        self,
        *,
        dry_run: bool = False,
        tool_config: dict[str, Any] | None = None,
        screenshot_dir: Any = None,
    ) -> ClaimOutcome:
        """安全骨架：始终返回 unknown（待登录/待校准），不启动 GUI/CLI、不打开网页、不点击、不重试。"""
        state = "unknown"
        action = plan_action(
            state,
            dry_run=dry_run,
            already_clicked=False,
            pending_login=True,
            calibrated=False,
            edition_confirmed=False,
        )
        detail = {
            "adapter": self.id,
            "dry_run": bool(dry_run),
            "calibrated": False,
            "pending_calibration": True,
            "pending_login": True,
            "pending_install": not LOCAL_CLI_FOUND,
            "cli_installed_locally": LOCAL_CLI_FOUND,
            "entry_untested": ENTRY_UNTESTED,
            "registered": AUTO_CLAIM_REGISTERED,
            "source_level": SOURCE_LEVEL,
            "source_verified": OFFICIAL_VERIFIED,
            "source_note": SOURCE_NOTE,
            "unit": "积分",
            "base_daily_reward": BASE_DAILY_REWARD,
            "cycle_days": CYCLE_DAYS,
            "streak_reward_days": list(STREAK_REWARD_DAYS),
            "streak_day_reward": STREAK_DAY_REWARD,
            "cycle_total_reward": CYCLE_TOTAL_REWARD,
            "expiry_days": EXPIRY_DAYS,
            "scope": SCOPE,
            "entry_client": ENTRY_CLIENT,
            "entry_cli": ENTRY_CLI,
            "cli_changelog_versions_relayed": list(CLI_CHANGELOG_VERSIONS_RELAYED),
            "edition_diff_verified": EDITION_DIFF_VERIFIED,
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
            "MiniMax Code 安全骨架：社区口径每日签到基础 400、第 4/7 天 1000、周累计 4000、30 天有效（官方未直接核实），"
            "当前 pending login、本机未发现 CLI、入口未实测（待校准）→ 保持 unknown，已停止且未启动 GUI/CLI、未打开网页、未点击、不重试",
            detail,
        )


__all__ = [
    "ACTION_CLICK_ONCE",
    "ACTION_STOP_ALREADY_CLAIMED",
    "ACTION_STOP_EDITION_UNCONFIRMED",
    "ACTION_STOP_NEED_CAPTCHA",
    "ACTION_STOP_NEED_LOGIN",
    "ACTION_STOP_NO_RETRY",
    "ACTION_STOP_UNKNOWN",
    "ACTION_WOULD_CLAIM",
    "AUTO_CLAIM_REGISTERED",
    "BASE_DAILY_REWARD",
    "CLI_CHANGELOG_VERSIONS_RELAYED",
    "CYCLE_DAYS",
    "CYCLE_TOTAL_REWARD",
    "EDITION_DIFF_VERIFIED",
    "ENTRY_CLI",
    "ENTRY_CLIENT",
    "ENTRY_UNTESTED",
    "EXPIRY_DAYS",
    "LOCAL_CHECK_DATE",
    "LOCAL_CLI_FOUND",
    "MiniMaxCodeAdapter",
    "OFFICIAL_VERIFIED",
    "SCOPE",
    "SOURCE_LEVEL",
    "SOURCE_NOTE",
    "STREAK_DAY_REWARD",
    "STREAK_REWARD_DAYS",
    "claim_valid_until",
    "cycle_rewards",
    "plan_action",
    "reward_for_streak_day",
]
