"""UI 自动化适配器基类：把 automation.run_ui_claim 的结果映射为 ClaimOutcome。

文件名以下划线开头，不会被 adapters.discover() 当作独立适配器加载。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

from .. import automation
from ..automation import (
    STATE_CLAIMED,
    STATE_ERROR,
    STATE_NEED_CAPTCHA,
    STATE_NEED_LOGIN,
    STATE_RATE_LIMITED,
    STATE_SOLD_OUT,
    STATE_SUCCESS,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    STATE_VERIFY_FAILED,
    STATE_WOULD_CLAIM,
    merge_profile,
    run_ui_claim,
)
from .base import BaseAdapter, ClaimOutcome, ClaimStatus

_STATUS_MAP = {
    STATE_SUCCESS: ClaimStatus.SUCCESS,
    STATE_CLAIMED: ClaimStatus.ALREADY_CLAIMED,
    STATE_WOULD_CLAIM: ClaimStatus.WOULD_CLAIM,
    STATE_NEED_LOGIN: ClaimStatus.NEED_LOGIN,
    STATE_NEED_CAPTCHA: ClaimStatus.NEED_CAPTCHA,
    STATE_UNKNOWN: ClaimStatus.UNKNOWN,
    # 名额已用完 / 活动已结束 / 被限流：不点击、需人工知晓；具体原因保留在 detail["state"]
    STATE_SOLD_OUT: ClaimStatus.UNKNOWN,
    STATE_UNAVAILABLE: ClaimStatus.UNKNOWN,
    STATE_RATE_LIMITED: ClaimStatus.UNKNOWN,
    STATE_VERIFY_FAILED: ClaimStatus.ERROR,
    STATE_ERROR: ClaimStatus.ERROR,
}

_DEFAULT_SCREENSHOT_DIR = Path(__file__).resolve().parents[2] / "data" / "screenshots"


class UiClaimAdapter(BaseAdapter):
    """带 ui_profile（全部相对窗口比例）的适配器基类。"""

    ui_profile: ClassVar[dict[str, Any]] = {}

    def effective_profile(self, tool_config: dict[str, Any] | None = None) -> dict[str, Any]:
        override = (tool_config or {}).get("ui_profile") if isinstance(tool_config, dict) else None
        return merge_profile(self.ui_profile, override if isinstance(override, dict) else None)

    def claim(
        self,
        *,
        dry_run: bool = False,
        tool_config: dict[str, Any] | None = None,
        screenshot_dir: str | Path | None = None,
        display: str | None = None,
        backend: Any | None = None,
        ocr: Any | None = None,
        budget_seconds: float | None = None,
    ) -> ClaimOutcome:
        profile = self.effective_profile(tool_config)

        def launch() -> Any:
            return self.launch(tool_config or {})

        outcome = run_ui_claim(
            profile,
            adapter_id=self.id,
            adapter_name=self.name,
            dry_run=dry_run,
            screenshot_dir=screenshot_dir or _DEFAULT_SCREENSHOT_DIR,
            display=display,
            launch=launch,
            backend=backend,
            ocr=ocr,
            budget_seconds=budget_seconds,
        )
        status = _STATUS_MAP.get(outcome.state, ClaimStatus.ERROR)
        detail = dict(outcome.detail)
        detail.setdefault("state", outcome.state)
        return ClaimOutcome(status, outcome.message, detail)


__all__ = ["UiClaimAdapter"]
