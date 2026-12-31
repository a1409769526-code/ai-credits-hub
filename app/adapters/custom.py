"""配置驱动的自定义客户端适配器：不写代码，即可把另一个客户端接进看板与 dry-run 验证路径。

在 config.json 里声明（全部为示例占位，请按自己机器上的真实情况填写）::

    "custom_adapters": {
      "my-client": {
        "name": "My Client",
        "daily_amount": 100,
        "refresh_time": "00:00",
        "claim_steps": ["打开客户端", "进入「每日领取」", "点击领取"],
        "window": {"classes": ["myclient"], "title": "My Client"},
        "ui_profile": {}
      }
    }

安全约束（与内置适配器相同，并且更保守）：
- **默认只识别、不点击**：没有显式写 ``"allow_claim_click": true`` 时，``claim``（即使不带 --dry-run）也只做
  导航 + 识别 + 截图，返回 ``would_claim`` / ``already_claimed`` / ``unknown``，并在 ``detail`` 里标注 ``click_disabled``。
- ``ui_profile`` 为空或未校准时只会得到 ``unknown``（未校准），绝不点击。
- 即使打开了 ``allow_claim_click``，仍然遵守全局规则：仅识别为未领取时点击一次、不重试、状态未知不点。
- 能力标注永远是「未验证」，除非用户本人在真实领取成功后填写 ``verified_note``（写明日期与结果）；配置不能把它变成「已验证」。
- 真实的 dry-run 会启动该客户端（需要 ``tools.<id>.launch_command``）并截图到 data/screenshots/，这一步由用户自己执行。
"""
from __future__ import annotations

import copy
import logging
import re
from typing import Any

from ..core import parse_hhmm
from ._ui import UiClaimAdapter
from .base import ClaimOutcome, ClaimStatus

ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
DEFAULT_NOTE = "自定义客户端：没有真实成功记录"


class CustomSpecError(ValueError):
    """custom_adapters 里的某一条声明不合法。"""


def validate_spec(tool_id: str, spec: Any) -> dict[str, Any]:
    """校验一条声明并返回规范化后的字典；不合法抛 CustomSpecError（消息不含任何配置值以外的敏感内容）。"""
    if not isinstance(tool_id, str) or not ID_PATTERN.match(tool_id):
        raise CustomSpecError(f"custom_adapters 的键 {tool_id!r} 不合法：只能用小写字母、数字、连字符，且以字母或数字开头（2-40 位）")
    if not isinstance(spec, dict):
        raise CustomSpecError(f"custom_adapters.{tool_id} 必须是对象")
    if not isinstance(spec.get("name"), str) or not spec["name"].strip():
        raise CustomSpecError(f"custom_adapters.{tool_id}.name 必须是非空字符串")
    amount = spec.get("daily_amount", 0)
    if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
        raise CustomSpecError(f"custom_adapters.{tool_id}.daily_amount 必须是不小于 0 的整数")
    refresh = spec.get("refresh_time")
    if refresh not in (None, ""):
        try:
            parse_hhmm(refresh)
        except ValueError as exc:
            raise CustomSpecError(f"custom_adapters.{tool_id}.refresh_time: {exc}") from exc
    steps = spec.get("claim_steps", [])
    if not isinstance(steps, list) or not all(isinstance(step, str) for step in steps):
        raise CustomSpecError(f"custom_adapters.{tool_id}.claim_steps 必须是字符串数组")
    profile = spec.get("ui_profile", {})
    if not isinstance(profile, dict):
        raise CustomSpecError(f"custom_adapters.{tool_id}.ui_profile 必须是对象")
    window = spec.get("window", {})
    if not isinstance(window, dict) or set(window) - {"classes", "title"}:
        raise CustomSpecError(f"custom_adapters.{tool_id}.window 只能包含 classes（字符串数组）与 title（字符串）")
    classes = window.get("classes", [])
    if not isinstance(classes, list) or not all(isinstance(c, str) and c for c in classes):
        raise CustomSpecError(f"custom_adapters.{tool_id}.window.classes 必须是非空字符串组成的数组")
    if not isinstance(window.get("title", ""), str):
        raise CustomSpecError(f"custom_adapters.{tool_id}.window.title 必须是字符串")
    expiry = spec.get("expiry_days")
    if expiry is not None and (isinstance(expiry, bool) or not isinstance(expiry, (int, float)) or expiry <= 0):
        raise CustomSpecError(f"custom_adapters.{tool_id}.expiry_days 必须是正数或 null")
    for key in ("allow_claim_click",):
        if not isinstance(spec.get(key, False), bool):
            raise CustomSpecError(f"custom_adapters.{tool_id}.{key} 必须是 true/false")
    for key in ("notes", "verified_note", "claim_reminder_text"):
        if not isinstance(spec.get(key, ""), str):
            raise CustomSpecError(f"custom_adapters.{tool_id}.{key} 必须是字符串")
    unknown = sorted(set(spec) - {"name", "daily_amount", "refresh_time", "claim_steps", "window", "ui_profile", "expiry_days", "allow_claim_click", "notes", "verified_note", "claim_reminder_text"})
    unknown = [key for key in unknown if not key.startswith("_")]
    if unknown:
        raise CustomSpecError(f"custom_adapters.{tool_id} 含未知键：{', '.join(unknown)}（以 _ 开头的键只作说明）")
    return copy.deepcopy(spec)


class CustomClientAdapter(UiClaimAdapter):
    """由 config.json 声明的客户端：行为与内置 UiClaimAdapter 相同，外加「默认不点击」的闸门。"""

    order = 500  # 排在内置适配器之后

    def __init__(self, tool_id: str, spec: dict[str, Any]) -> None:
        normalized = validate_spec(tool_id, spec)
        self.id = tool_id
        self.name = normalized["name"].strip()
        self.daily_amount = int(normalized.get("daily_amount") or 0)
        self.refresh_time = normalized.get("refresh_time") or None
        self.claim_steps = tuple(normalized.get("claim_steps") or [])
        self.notes = normalized.get("notes") or ""
        self.expiry_days = normalized.get("expiry_days")
        self.claim_reminder_text = normalized.get("claim_reminder_text") or ""
        self.allow_claim_click = bool(normalized.get("allow_claim_click", False))
        profile = copy.deepcopy(normalized.get("ui_profile") or {})
        window = normalized.get("window") or {}
        if window.get("classes"):
            profile.setdefault("window_classes", list(window["classes"]))
        if window.get("title"):
            profile.setdefault("window_title", window["title"])
        self.ui_profile = profile
        # 配置不能把自定义客户端标成「已验证」：只有用户本人在真实成功后写下 verified_note 才算
        note = normalized.get("verified_note") or ""
        self.auto_claim_verified = bool(note.strip())
        self.auto_claim_note = note.strip() or DEFAULT_NOTE
        self.spec = normalized

    def effective_profile(self, tool_config: dict[str, Any] | None = None) -> dict[str, Any]:
        # tools.<id>.ui_profile 仍然可以微调，但不能绕过 allow_claim_click 闸门
        profile = super().effective_profile(tool_config)
        if not self.allow_claim_click:
            profile["allow_claim_click"] = False
        return profile

    def claim(self, *, dry_run: bool = False, tool_config: dict[str, Any] | None = None, **kwargs: Any) -> ClaimOutcome:
        if dry_run or self.allow_claim_click:
            return super().claim(dry_run=dry_run, tool_config=tool_config, **kwargs)
        # 未打开点击闸门：按 dry-run 执行（导航 + 识别 + 截图），并在结果里说明原因
        outcome = super().claim(dry_run=True, tool_config=tool_config, **kwargs)
        outcome.detail["click_disabled"] = True
        outcome.detail["reason_code"] = "click_disabled"
        if outcome.status is ClaimStatus.WOULD_CLAIM:
            outcome.message = f"{self.name}：识别为未领取，但该自定义客户端未打开 allow_claim_click，未点击。"
        return outcome


def load_custom_adapters(specs: Any) -> list[str]:
    """注册 config.json 的 custom_adapters。单条出错只记日志（不含配置值）、不影响其它条目。

    同一 ID 的自定义适配器可被重复注册（配置更新后重建 Hub 时使用）；与内置适配器 ID 冲突的条目会被跳过。
    """
    from . import AdapterError, get_adapter, register

    if specs is None:
        return []
    if not isinstance(specs, dict):
        raise CustomSpecError("custom_adapters 必须是对象，键为工具 ID")
    loaded: list[str] = []
    log = logging.getLogger("aich")
    for tool_id, spec in specs.items():
        if str(tool_id).startswith("_"):
            continue
        try:
            existing = get_adapter(tool_id)
            if existing is not None and not isinstance(existing, CustomClientAdapter):
                raise CustomSpecError(f"custom_adapters.{tool_id} 与内置适配器 ID 冲突，已跳过")
            register(CustomClientAdapter(tool_id, spec), replace=existing is not None)
        except (CustomSpecError, AdapterError) as exc:
            log.warning("自定义适配器未加载：%s", exc)
            continue
        loaded.append(tool_id)
    return loaded


__all__ = ["DEFAULT_NOTE", "CustomClientAdapter", "CustomSpecError", "load_custom_adapters", "validate_spec"]
