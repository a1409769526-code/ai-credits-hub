"""可靠性基础件：有限重试（指数退避 + 抖动）、时间预算、结构化错误分类。

设计约束（与 README「安全规则」一致）：
- **领取点击永不自动重试**：一次点击之后的任何失败都只记录并交人工确认（点击台账）。
  这里只对“幂等且安全”的动作重试：等锁、通知投递、导出写文件等；
- 所有等待都可注入 ``sleep`` / ``rng`` / ``clock``，离线测试确定性可复现；
- 错误分类只依据适配器返回的 ``status`` 与 ``detail``（不猜测平台行为），给出
  ``code``（稳定错误码）/ ``category`` / ``retryable``（仅表示“稍后重试是否合理”，
  框架本身不会据此自动再点领取）。
"""
from __future__ import annotations

import random
import time
from dataclasses import dataclass
from typing import Any, Callable, Generic, TypeVar

T = TypeVar("T")


# ---- 重试策略 -------------------------------------------------------------------
@dataclass(frozen=True)
class RetryPolicy:
    """有限重试：最多 ``attempts`` 次尝试（含首次），第 n 次重试前等待
    ``min(max_delay, base_delay * factor ** (n - 1)) * (1 ± jitter)``。"""

    attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 8.0
    factor: float = 2.0
    jitter: float = 0.25
    budget: float = 0.0  # 总预算（秒），<= 0 表示不限

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError("attempts 必须 >= 1")
        if self.base_delay < 0 or self.max_delay < 0 or self.budget < 0:
            raise ValueError("延迟与预算不能为负数")
        if not 0 <= self.jitter < 1:
            raise ValueError("jitter 必须在 [0, 1) 内")
        if self.factor < 1:
            raise ValueError("factor 必须 >= 1")

    @classmethod
    def from_config(cls, data: dict[str, Any] | None) -> "RetryPolicy":
        """从配置片段构造（缺失键取默认值；非法取值回退默认值，不抛异常）。"""
        try:
            return cls(
                attempts=int((data or {}).get("attempts", cls.attempts)),
                base_delay=float((data or {}).get("base_delay", cls.base_delay)),
                max_delay=float((data or {}).get("max_delay", cls.max_delay)),
                factor=float((data or {}).get("factor", cls.factor)),
                jitter=float((data or {}).get("jitter", cls.jitter)),
                budget=float((data or {}).get("budget", cls.budget)),
            )
        except (TypeError, ValueError):
            return cls()


def backoff_delay(policy: RetryPolicy, attempt: int, rng: random.Random | None = None) -> float:
    """第 ``attempt`` 次重试（从 1 起）之前的等待秒数：指数退避 + 比例抖动，封顶 ``max_delay``。"""
    if attempt < 1:
        return 0.0
    delay = min(policy.max_delay, policy.base_delay * (policy.factor ** (attempt - 1)))
    if policy.jitter > 0:
        generator = rng if rng is not None else random
        delay *= 1 + generator.uniform(-policy.jitter, policy.jitter)
    return max(0.0, delay)


@dataclass
class RetryResult(Generic[T]):
    value: T | None = None
    attempts: int = 0
    delays: list[float] | None = None
    error: BaseException | None = None

    def __post_init__(self) -> None:
        if self.delays is None:
            self.delays = []

    @property
    def ok(self) -> bool:
        return self.error is None

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "attempts": self.attempts, "delays": [round(d, 4) for d in self.delays or []], "error": str(self.error) if self.error else None}


def retry_call(
    fn: Callable[[], T],
    *,
    policy: RetryPolicy,
    retry_on: tuple[type[BaseException], ...] = (Exception,),
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
    clock: Callable[[], float] = time.monotonic,
    on_retry: Callable[[int, BaseException, float], None] | None = None,
) -> RetryResult[T]:
    """执行 ``fn``，失败且属于 ``retry_on`` 时按策略重试。

    - 不在 ``retry_on`` 内的异常立即原样抛出（不可重试的错误不该被吞掉）；
    - 超过 ``attempts`` 或超出总预算 ``budget`` 后停止，返回 ``RetryResult(error=最后一次异常)``；
    - ``RetryResult`` 记录实际尝试次数与每次等待，便于审计与测试。
    """
    result = RetryResult[T]()
    started = clock()
    attempt = 0
    while True:
        attempt += 1
        try:
            result.value = fn()
            result.attempts = attempt
            result.error = None  # 之前几次失败不应让最终成功被判为失败
            return result
        except retry_on as exc:  # noqa: PERF203 - 需要按次数与预算判断是否继续
            result.attempts = attempt
            result.error = exc
            if attempt >= policy.attempts:
                return result
            delay = backoff_delay(policy, attempt, rng)
            if policy.budget > 0 and clock() - started + delay > policy.budget:
                return result  # 再等就超出总预算：不再重试
            if on_retry is not None:
                on_retry(attempt, exc, delay)
            (result.delays or []).append(delay)
            sleep(delay)
        except BaseException as exc:  # 不在 retry_on 内：不可重试，原样抛出
            result.attempts = attempt
            raise exc


# ---- 结构化错误分类 -------------------------------------------------------------
class Category:
    """错误大类（看板筛选 / 通知路由用）。"""

    OK = "ok"
    AUTH = "auth"
    RECOGNITION = "recognition"
    PRECONDITION = "precondition"
    ENVIRONMENT = "environment"
    CONCURRENCY = "concurrency"
    TERMINAL = "terminal"
    CONFIG = "config"
    STORAGE = "storage"
    INTERNAL = "internal"


CATEGORY_LABEL = {
    Category.OK: "正常",
    Category.AUTH: "登录 / 验证码",
    Category.RECOGNITION: "识别",
    Category.PRECONDITION: "前置条件",
    Category.ENVIRONMENT: "运行环境",
    Category.CONCURRENCY: "并发",
    Category.TERMINAL: "终态",
    Category.CONFIG: "配置",
    Category.STORAGE: "本地数据",
    Category.INTERNAL: "程序异常",
}

# code -> (category, retryable, 中文说明)
ERROR_CODES: dict[str, tuple[str, bool, str]] = {
    "ok": (Category.OK, False, "成功 / 已领 / 仅识别 / 未开放"),
    "need_login": (Category.AUTH, False, "登录已失效，需本人登录"),
    "need_captcha": (Category.AUTH, False, "出现验证码 / 人机验证"),
    "unknown_state": (Category.RECOGNITION, False, "无法可靠识别领取状态"),
    "verify_failed": (Category.RECOGNITION, False, "点击后未能验证为已领取"),
    "click_failed": (Category.RECOGNITION, False, "点击领取时异常（可能已点）"),
    "not_calibrated": (Category.PRECONDITION, False, "点击路径未校准"),
    "navigation_guard": (Category.PRECONDITION, False, "窗口宽度偏离校准布局"),
    "layout_guard": (Category.PRECONDITION, False, "界面布局与校准不符"),
    "repeat_click_blocked": (Category.PRECONDITION, False, "本轮已点过且未验证成功，待人工确认"),
    "sold_out": (Category.TERMINAL, False, "名额已用完"),
    "unavailable": (Category.TERMINAL, False, "活动已结束或暂不可领取"),
    "rate_limited": (Category.TERMINAL, True, "请求过于频繁 / 被限流，稍后可再试"),
    "lock_busy": (Category.CONCURRENCY, True, "另一个领取进程正在运行"),
    "window_not_found": (Category.ENVIRONMENT, True, "未找到客户端窗口"),
    "launch_failed": (Category.ENVIRONMENT, False, "客户端启动失败"),
    "tool_missing": (Category.ENVIRONMENT, False, "缺少 xdotool / scrot 等本机工具"),
    "timeout": (Category.ENVIRONMENT, True, "超时，已在点击前停止"),
    "capture_failed": (Category.ENVIRONMENT, True, "截图失败，未点击"),
    "window_changed": (Category.ENVIRONMENT, True, "窗口被移动 / 缩放 / 关闭，未点击"),
    "config_error": (Category.CONFIG, False, "配置错误"),
    "storage_error": (Category.STORAGE, True, "本地数据读写失败"),
    "adapter_error": (Category.INTERNAL, False, "适配器执行异常"),
}

RATE_LIMIT_HINTS = ("too many requests", "rate limit", "rate exceeded", "请求过于频繁", "操作过于频繁", "http 429")


@dataclass(frozen=True)
class ErrorInfo:
    code: str
    category: str
    retryable: bool
    label: str

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "category": self.category, "retryable": self.retryable, "label": self.label}


def error_info(code: str) -> ErrorInfo:
    category, retryable, label = ERROR_CODES.get(code, (Category.INTERNAL, False, "未知错误"))
    return ErrorInfo(code, category, retryable, label)


_OK_STATUSES = {"success", "already_claimed", "would_claim", "not_open"}
_AUTH_STATUSES = {"need_login": "need_login", "need_captcha": "need_captcha"}


def classify_outcome(status: Any, detail: dict[str, Any] | None = None, message: str = "") -> ErrorInfo:
    """把一次领取结果归为稳定错误码。

    只看 ``status``（ClaimStatus 或其字符串值）、``message`` 与 ``detail`` 里的显式线索（``reason_code``、
    ``method``、``state``、``clicked``、``lock_skipped`` 等）；信息不足时归 ``unknown_state`` /
    ``adapter_error``，不臆测原因。发生过点击的失败一律不可重试。
    """
    detail = detail or {}
    status_value = getattr(status, "value", status)
    status_value = str(status_value) if status_value is not None else ""
    clicked = bool(detail.get("clicked"))

    if detail.get("lock_skipped"):
        return error_info("lock_busy")
    if status_value in _OK_STATUSES:
        return error_info("ok")
    if status_value in _AUTH_STATUSES:
        return error_info(_AUTH_STATUSES[status_value])

    method = detail.get("method")
    if method == "navigation_guard":
        return error_info("navigation_guard")
    if method == "layout_guard":
        return error_info("layout_guard")
    if detail.get("repeat_click_blocked"):
        return error_info("repeat_click_blocked")

    state = detail.get("state")
    text = " ".join(str(detail.get(key) or "") for key in ("ocr_excerpt", "recheck_ocr_excerpt")).lower()
    if state == "sold_out":
        return error_info("sold_out")
    if state == "unavailable" or state == "rate_limited":
        limited = state == "rate_limited" or any(hint in text for hint in RATE_LIMIT_HINTS)
        return error_info("rate_limited" if limited else "unavailable")

    reason = detail.get("reason_code")
    if reason in ERROR_CODES:
        info = error_info(str(reason))
        # 发生过点击的“环境类”失败不能当作可重试：点击可能已经生效
        if clicked and info.code in ("timeout", "capture_failed", "window_changed"):
            return error_info("verify_failed" if detail.get("verified") is False else "click_failed")
        return info

    if detail.get("window_changed"):
        return error_info("click_failed" if clicked else "window_changed")
    if detail.get("pending_click_calibration") or detail.get("calibrated") is False or detail.get("pending_calibration"):
        return error_info("not_calibrated")

    if clicked:
        return error_info("verify_failed" if status_value in ("error", "verify_failed") or detail.get("verified") is False else "click_failed")

    lowered = (message or "").lower()
    if status_value == "error":
        if "缺少本机依赖" in lowered or ("xdotool" in lowered and "scrot" in lowered):
            return error_info("tool_missing")
        if "截图" in lowered and "失败" in lowered:
            return error_info("capture_failed")
        if "时间预算" in lowered or "超时" in lowered:
            return error_info("timeout")
        if "窗口位置" in lowered or "窗口已关闭" in lowered or "几何" in lowered:
            return error_info("window_changed")
        if "启动失败" in lowered:
            return error_info("launch_failed")
        return error_info("adapter_error")
    if "未找到" in lowered and "窗口" in lowered:
        return error_info("window_not_found")
    return error_info("unknown_state")


def attach_error(outcome: Any) -> Any:
    """把分类结果写回 ``outcome.detail['error']``（原地修改并返回 outcome），供 CLI --json / 看板 / 通知使用。"""
    detail = getattr(outcome, "detail", None)
    if not isinstance(detail, dict):
        return outcome
    info = classify_outcome(getattr(outcome, "status", None), detail, getattr(outcome, "message", "") or "")
    if info.code != "ok":
        detail["error"] = info.to_dict()
    else:
        detail.pop("error", None)
    return outcome


__all__ = [
    "CATEGORY_LABEL",
    "Category",
    "ERROR_CODES",
    "ErrorInfo",
    "RATE_LIMIT_HINTS",
    "RetryPolicy",
    "RetryResult",
    "attach_error",
    "backoff_delay",
    "classify_outcome",
    "error_info",
    "retry_call",
]
