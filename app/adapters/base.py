"""适配器统一协议（基类）与安全占位实现。

设计约定（详见 README「安全说明」「适配器开发」）：
- 本工具只做“提醒 + 入口导航 + 手动记录”，不保存任何账号密码；
- 不读取、不复制客户端的 cookie / token / 本地凭证文件；
- detect_login / claim 的默认实现是安全占位：不做任何检测或自动操作，
  永远返回 UNKNOWN / NOT_IMPLEMENTED，领取由用户在客户端内手动完成。
"""
from __future__ import annotations

import enum
from dataclasses import dataclass, field
import sys
from typing import Any, ClassVar

from ..launcher import LaunchOutcome, launch_tool


class LoginState(enum.Enum):
    LOGGED_IN = "logged_in"
    LOGGED_OUT = "logged_out"
    UNKNOWN = "unknown"


class ClaimStatus(enum.Enum):
    SUCCESS = "success"
    ALREADY_CLAIMED = "already_claimed"
    NOT_IMPLEMENTED = "not_implemented"
    NEED_LOGIN = "need_login"
    NEED_CAPTCHA = "need_captcha"
    UNKNOWN = "unknown"          # 状态识别不确定：绝不盲点
    WOULD_CLAIM = "would_claim"  # dry-run：识别为未领取，仅导航识别未点击
    NOT_OPEN = "not_open"        # 当前不在可领取时段（批次型活动）：不启动 GUI、不记录、不算错误
    ERROR = "error"


class AdapterError(Exception):
    """适配器定义不合法或注册失败。"""


@dataclass
class LoginProbe:
    state: LoginState
    message: str = ""


@dataclass
class ClaimOutcome:
    status: ClaimStatus
    message: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status in (ClaimStatus.SUCCESS, ClaimStatus.ALREADY_CLAIMED)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "status": self.status.value, "message": self.message, "detail": dict(self.detail)}


CAPABILITY_SUPPORTED = "supported"      # 实现了自动领取，且在真实客户端上验证成功过
CAPABILITY_UNVERIFIED = "unverified"    # 实现了点击路径，但没有真实成功样本
CAPABILITY_UNSUPPORTED = "unsupported"  # 不点击（安全占位 / 只读识别），只能手动领取后标记
CAPABILITY_LABEL = {
    CAPABILITY_SUPPORTED: "已验证",
    CAPABILITY_UNVERIFIED: "未验证",
    CAPABILITY_UNSUPPORTED: "不支持",
}


class BaseAdapter:
    """所有工具适配器的基类。子类只需覆盖类属性并（可选地）实现 detect_login / claim。"""

    # ---- 必填元数据 ------------------------------------------------------
    id: ClassVar[str] = ""                 # 唯一 ID（小写字母/数字/连字符），同时是 config.json 的键
    name: ClassVar[str] = ""               # 展示名称
    daily_amount: ClassVar[int] = 0        # 每日可领积分
    refresh_time: ClassVar[str | None] = None   # 每日刷新时刻 "HH:MM"；None = 未知，使用 default_refresh_time
    claim_steps: ClassVar[tuple[str, ...]] = ()   # 客户端内的领取入口步骤

    # ---- 可选元数据 ------------------------------------------------------
    order: ClassVar[int] = 100             # 看板排序，越小越靠前
    expiry_days: ClassVar[int | None] = None     # 积分有效天数；None = 未知
    notes: ClassVar[str] = ""              # 补充说明
    website: ClassVar[str] = ""
    launch_hints: ClassVar[dict[str, str]] = {}  # 各平台启动命令示例（仅用于提示，不会自动执行）
    # 非每日周期的工具（如批次型活动）可覆盖以下类属性，其余工具保持每日周期语义：
    amount_label: ClassVar[str] = ""      # 额度展示文案（为空时按“每日 {daily_amount} 积分”展示）
    amount_short: ClassVar[str] = ""      # CLI 表格里的简短额度（如“1 亿 tokens/批”）
    refresh_label: ClassVar[str] = ""     # CLI 表格里的简短刷新说明（如“周五21:00/周六00:00”）
    remind_at_period_start: ClassVar[bool] = False  # 到点提醒改为“周期开始时”（每批次一次）
    claim_reminder_text: ClassVar[str] = ""        # 自定义到点提醒文案（为空时用通用每日提醒）

    # ---- 自动领取能力（如实标注，不夸大）--------------------------------
    # ``auto_claim_level`` 为空时按 ``claim()`` 是否实现 + ``auto_claim_verified`` 推断：
    # 未实现（安全占位）→ unsupported；实现了点击路径但从未在真实客户端验证 → unverified；
    # 有真实成功样本 → supported。设计上就不点击的工具（如只读巡检）应显式声明 unsupported。
    auto_claim_level: ClassVar[str | None] = None
    auto_claim_verified: ClassVar[bool | None] = None
    auto_claim_note: ClassVar[str] = ""   # 一句话说明验证情况（日期 / 原因），只写真实发生过的事
    auto_claim_short: ClassVar[str] = ""  # 列表里的简短限定（如「只识别不点击」）；不支持且为空时显示「安全占位」

    # ---- 余额 --------------------------------------------------------------
    # 目前没有任何适配器能自动读取余额：余额只能由用户手动录入（看板 / balance 命令），一律标「未核验」。
    # 将来若某适配器实现了真正的只读余额查询，再把 ``balance_reader`` 写成实现方式的简短说明；
    # 没有真实数据源时不要实现，更不要估算或伪造余额。
    balance_unit: ClassVar[str] = "积分"
    balance_reader: ClassVar[str] = ""  # 空 = 不支持自动读取

    # ---- 能力接口 --------------------------------------------------------
    def detect_login(self) -> LoginProbe:
        """安全占位：不检测登录态。真实实现只能使用客户端官方公开接口（如 CLI 的 whoami、
        客户端对外暴露的本机接口），不得读取 cookie/token/凭证文件；拿不准就返回 UNKNOWN。"""
        return LoginProbe(
            LoginState.UNKNOWN,
            "未实现登录态检测（安全占位）：本工具不读取客户端的 cookie/token，请在客户端内确认已登录。",
        )

    def claim(self, *, dry_run: bool = False, tool_config: dict[str, Any] | None = None, screenshot_dir: Any = None) -> ClaimOutcome:
        """安全占位：不自动领取。真实实现的契约：
        1. 先识别登录态/验证码，未登录直接返回 NEED_LOGIN，出现验证码返回 NEED_CAPTCHA；
        2. 已领取返回 ALREADY_CLAIMED 且不点击；状态未知返回 UNKNOWN 且不盲点；
        3. 仅识别为未领取时点击一次并验证，成功返回 SUCCESS（由框架记录 source="auto"）；
        4. dry_run=True 时只导航与识别、不点击领取，返回 ALREADY_CLAIMED 或 WOULD_CLAIM；
        5. 失败不重试；框架（Hub.claim）负责把 NEED_LOGIN/NEED_CAPTCHA/UNKNOWN/ERROR
           写入看板提醒，不会自动重试或绕过验证码。"""
        return ClaimOutcome(
            ClaimStatus.NOT_IMPLEMENTED,
            "未实现自动领取（安全占位）：请按入口步骤在客户端内手动领取，然后点击“标记已领”。",
        )

    def launch(self, tool_config: dict[str, Any] | None = None) -> LaunchOutcome:
        """按 config.json 中用户配置的命令打开客户端；未配置时返回提示而非报错。"""
        return launch_tool(self, tool_config)

    def capability(self) -> dict[str, Any]:
        """自动领取能力的如实标注（supported / unverified / unsupported）、资料等级与注册状态。"""
        cls = type(self)
        level = getattr(self, "auto_claim_level", None)  # 实例属性优先（自定义客户端），其次是类属性
        if level not in CAPABILITY_LABEL:
            implemented = cls.claim is not BaseAdapter.claim
            if not implemented:
                level = CAPABILITY_UNSUPPORTED
            else:
                level = CAPABILITY_SUPPORTED if getattr(self, "auto_claim_verified", None) is True else CAPABILITY_UNVERIFIED
        from . import get_adapter  # 延迟导入：注册表导入本模块

        return {
            "auto_claim": level,
            "auto_claim_label": CAPABILITY_LABEL[level],
            "auto_claim_note": getattr(self, "auto_claim_note", "") or "",
            "auto_claim_short": getattr(self, "auto_claim_short", "") or "",
            "source_level": getattr(cls, "SOURCE_LEVEL", None) or getattr(sys.modules.get(cls.__module__), "SOURCE_LEVEL", ""),
            "registered": get_adapter(self.id) is not None,
            "detect_login": cls.detect_login is not BaseAdapter.detect_login,
        }

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "daily_amount": self.daily_amount,
            "refresh_time": self.refresh_time,
            "expiry_days": self.expiry_days,
            "notes": self.notes,
            "website": self.website,
            "claim_steps": list(self.claim_steps),
            "launch_hints": dict(self.launch_hints or {}),
            "auto_claim": type(self).claim is not BaseAdapter.claim,
            "detect_login": type(self).detect_login is not BaseAdapter.detect_login,
        }
