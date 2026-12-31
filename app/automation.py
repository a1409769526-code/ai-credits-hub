"""UI 自动化自动领取层：激活窗口 → 按相对坐标导航 → 截图取证 → 识别状态 → 仅未领时点击一次。

安全边界（与 README「自动领取」一致）：
- 复用客户端自身已登录状态，不保存/不读取任何密码、cookie、token；
- 坐标全部为相对窗口比例（每个适配器的 ``ui_profile``，可在 config.json 的
  ``tools.<id>.ui_profile`` 覆盖），不写死绝对像素；
- 状态识别可插拔：系统有 ``tesseract`` 时优先 OCR 文本匹配（Claim/Claimed/已领取/
  登录/验证码/名额用完等）；无 OCR 时回退按钮区域像素/颜色统计（灰度=已领、黑色=可领）；
- 识别为 unknown 时绝不点击；识别为已领时不点击；检测到登录失效/验证码立即停止；
- 单次尝试：最多点击一次领取并验证一次，失败不重试。

循环加固（2026-12-26，均有离线回归）：
- ``button.claimed_requirements`` / ``claimable_requirements``：按钮规则（像素与 OCR）生效的必要条件，
  即“目标界面确实打开着”的正向锚点；不满足一律 unknown；
- ``navigation_guard``（宽度）/ ``layout_guard``（布局标识区域）：导航点击**之前**拦截未校准的窗口状态；
- ``pre_recognize_claimed``：激活后的首张截图已显示已领（且锚点命中）→ 连导航都不做；
- 点击前复核：重新截图识别，仍是 claimable 才点击；点击前核对窗口几何未变（后端支持时）；
- ``allow_claim_click=false``：适配器可彻底禁用自动点击（识别为可领只报告）；
- 终态 sold_out / unavailable：名额用完或活动已结束，不点击。
"""
from __future__ import annotations

import copy
import os
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from . import screen

STATE_CLAIMED = "claimed"
STATE_CLAIMABLE = "claimable"
STATE_NEED_LOGIN = "need_login"
STATE_NEED_CAPTCHA = "need_captcha"
STATE_UNKNOWN = "unknown"
# 终态（绝不点击）：限量名额已用完 / 活动已结束或暂不可领取 / 请求过于频繁（限流）
STATE_SOLD_OUT = "sold_out"
STATE_UNAVAILABLE = "unavailable"
STATE_RATE_LIMITED = "rate_limited"
# 内部结果状态（适配器再映射到 ClaimStatus）
STATE_SUCCESS = "success"
STATE_WOULD_CLAIM = "would_claim"
STATE_ERROR = "error"
STATE_VERIFY_FAILED = "verify_failed"

# 识别为这些状态时一律不点击（除 claimable 外的全部状态）
NO_CLICK_STATES = (STATE_NEED_CAPTCHA, STATE_NEED_LOGIN, STATE_CLAIMED, STATE_SOLD_OUT, STATE_UNAVAILABLE, STATE_RATE_LIMITED)

# 单次领取流程的默认时间预算（秒）：从激活窗口到点击领取之间若超过预算，在点击前停止。
# 客户端卡顿 / xdotool 挂起时不至于长时间占着锁与桌面；可在 ui_profile.budget_seconds 覆盖。
DEFAULT_BUDGET_SECONDS = 120.0

# 文本关键词（按优先级从高到低匹配；小写比较）
DEFAULT_TEXT_PATTERNS: dict[str, tuple[str, ...]] = {
    "need_captcha": (
        "captcha",
        "verify you are human",
        "security check",
        "验证码",
        "人机验证",
        "滑动验证",
        "安全验证",
    ),
    "need_login": (
        "sign in",
        "sign up",
        "log in",
        "login",
        "session expired",
        "登录",
        "注册",
        "扫码登录",
        "登录已过期",
    ),
    "claimed": (
        "claimed today",
        "already claimed",
        "claimed",
        "checked in",
        "check-in completed",
        "已领取",
        "已领",
        "今日已领",
        "已签到",
        "已签到领取",
    ),
    "sold_out": (
        # ZCode 客户端字符串表 manualClaimPlan.claim.failure.quotaExhausted（限量名额已用完）
        "claim quota has been exhausted",
        "领取名额已用完",
        "sold out",
        "已抢完",
        "已领完",
    ),
    "unavailable": (
        # ZCode 客户端字符串表 manualClaimPlan.claim.failure.unavailable（活动已结束或套餐暂不可领取）
        "this offer has ended",
        "活动已结束",
        "套餐暂不可领取",
    ),
    # 2026-12-27 新增：客户端提示请求过于频繁 / 被限流。只是把它从 unknown 里区分出来（同样不点击、
    # 不重试），以便调度预览与通知把它标为“稍后可再试”——本工具不调用任何平台接口，模式来自通用文案。
    "rate_limited": (
        "too many requests",
        "rate limit",
        "rate exceeded",
        "http 429",
        "请求过于频繁",
        "操作过于频繁",
    ),
    "claimable": (
        "claim 100",
        "claim 50",
        "claim credits",
        "claim daily",
        "claim",
        "check in",
        "check-in",
        "daily check-in",
        "领取",
        "签到",
    ),
}

TEXT_PRIORITY = ("need_captcha", "need_login", "claimed", "sold_out", "unavailable", "rate_limited", "claimable")


# ---- 文本分类（纯函数，单元测试重点） -----------------------------------------
def classify_text(text: str | None, patterns: dict[str, Iterable[str]] | None = None) -> str | None:
    """把 OCR 文本分类为 need_captcha / need_login / claimed / sold_out / unavailable / rate_limited / claimable；
    无法判断返回 None。

    优先级：验证码 > 登录 > 已领取 > 名额用完 > 活动结束 > 限流 > 可领取。这样“Claim 100 credits daily（标题）+
    Claimed today（按钮）”同时出现时判为已领取，“Today's claim quota has been exhausted”判 sold_out
    而不会被其中的 claim 误判为可领。"""
    if not text or not text.strip():
        return None
    lowered = text.lower()
    merged = copy.deepcopy(DEFAULT_TEXT_PATTERNS)
    for key, values in (patterns or {}).items():
        if key in merged:
            merged[key] = tuple(values)
        else:
            merged[key] = tuple(values)
    for state in TEXT_PRIORITY:
        for keyword in merged.get(state, ()):
            if keyword and keyword.lower() in lowered:
                return state
    return None


def _matches_pixel(stats: dict[str, float], spec: dict[str, Any]) -> bool:
    if not spec or stats.get("count", 0) <= 0:
        return False
    if "min_saturation" in spec and stats["mean_saturation"] < float(spec["min_saturation"]):
        return False
    if "max_saturation" in spec and stats["mean_saturation"] > float(spec["max_saturation"]):
        return False
    if "min_luminance" in spec and stats["mean_luminance"] < float(spec["min_luminance"]):
        return False
    if "max_luminance" in spec and stats["mean_luminance"] > float(spec["max_luminance"]):
        return False
    if "min_luminance_std" in spec and stats.get("luminance_std", 0.0) < float(spec["min_luminance_std"]):
        return False
    if "max_luminance_std" in spec and stats.get("luminance_std", 0.0) > float(spec["max_luminance_std"]):
        return False
    if "min_color_ratio" in spec and stats["color_ratio"] < float(spec["min_color_ratio"]):
        return False
    if "max_color_ratio" in spec and stats["color_ratio"] > float(spec["max_color_ratio"]):
        return False
    if "min_green_ratio" in spec and stats["green_ratio"] < float(spec["min_green_ratio"]):
        return False
    if "max_green_ratio" in spec and stats["green_ratio"] > float(spec["max_green_ratio"]):
        return False
    if "min_dark_ratio" in spec and stats.get("dark_ratio", 0.0) < float(spec["min_dark_ratio"]):
        return False
    if "max_dark_ratio" in spec and stats.get("dark_ratio", 0.0) > float(spec["max_dark_ratio"]):
        return False
    if "min_bright_ratio" in spec and stats.get("bright_ratio", 0.0) < float(spec["min_bright_ratio"]):
        return False
    if "max_bright_ratio" in spec and stats.get("bright_ratio", 0.0) > float(spec["max_bright_ratio"]):
        return False
    return True


def classify_pixel(stats: dict[str, float], pixel_spec: dict[str, Any]) -> str | None:
    """无 OCR 回退：按按钮区域颜色统计判断。

    ``pixel_spec`` 形如 {"claimed": {...阈值...}, "claimable": {...阈值...}}。
    按配置顺序逐项匹配（need_captcha / need_login / claimed / claimable 中配置了的）；都不匹配返回 None（unknown）。"""
    for state in ("need_captcha", "need_login", "claimed", "claimable"):
        spec = (pixel_spec or {}).get(state)
        if spec and _matches_pixel(stats, spec):
            return state
    return None


# ---- profile 合并 ------------------------------------------------------------
def merge_profile(default: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
    """深合并默认 profile 与用户覆盖（config.json 的 tools.<id>.ui_profile）。"""
    result = copy.deepcopy(default)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge_profile(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


# ---- 结果对象 ----------------------------------------------------------------
@dataclass
class UiOutcome:
    state: str
    message: str
    detail: dict[str, Any] = field(default_factory=dict)


# ---- 真实后端（xdotool / scrot / 可选 tesseract） -----------------------------
class X11Backend:
    """默认后端：调用本机 xdotool/scrot；截图保存到 data/screenshots/。"""

    def __init__(self, display: str | None = None, ocr: Any = None) -> None:
        self.display = display if display is not None else os.environ.get("DISPLAY") or screen.DEFAULT_DISPLAY
        self._ocr = ocr
        self._ocr_checked = ocr is not None

    def missing_tools(self) -> list[str]:
        return screen.require_tools()

    def last_error(self) -> str | None:
        """本线程最近一次子命令的失败原因（timeout / spawn_failed），供流程标注结构化错误码。"""
        return screen.last_error()

    def find_window(self, profile: dict[str, Any]) -> screen.WindowInfo | None:
        return screen.find_window(
            profile.get("window_classes") or [],
            profile.get("window_titles") or [],
            display=self.display,
        )

    def activate_maximize(self, window_id: str) -> screen.WindowInfo | None:
        return screen.activate_and_maximize(window_id, display=self.display)

    def window_geometry(self, window_id: str) -> screen.WindowInfo | None:
        """重新读取窗口几何：点击前核对窗口未被移动/缩放（后端可选能力，测试后端可不实现）。"""
        return screen.window_geometry(window_id, display=self.display)

    def capture(self, path: Path, win: screen.WindowInfo) -> Path | None:
        return screen.screenshot(path, region=(win.x, win.y, win.width, win.height), display=self.display)

    def click(self, win: screen.WindowInfo, rel_x: float, rel_y: float) -> tuple[int, int]:
        return screen.click_relative(win, rel_x, rel_y, display=self.display)

    def key(self, key: str) -> None:
        screen.press_key(key, display=self.display)

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)

    def read_png(self, path: Path) -> screen.PngImage:
        return screen.read_png(path)

    def ocr_text(self, image: screen.PngImage, region: Iterable[float] | None, langs: str) -> str | None:
        if not self._ocr_checked:
            self._ocr = screen.TesseractOcr.detect()
            self._ocr_checked = True
        if self._ocr is None:
            return None
        crop = image.crop(screen.resolve_box(region, image.width, image.height)) if region else image
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as fh:
                tmp_path = Path(fh.name)
            screen.write_png(tmp_path, crop)
            return self._ocr.recognize(tmp_path, langs)
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass


# ---- 识别辅助 ----------------------------------------------------------------
def _pixel_rule_matches(image: screen.PngImage, item: dict[str, Any], state: str) -> bool:
    """判断一条证据项 region/pixel[state] 是否在截图上命中（纯像素，无阈值推断）。"""
    region = item.get("region") if isinstance(item, dict) else None
    spec = ((item.get("pixel") or {}).get(state)) if isinstance(item, dict) else None
    if region is None or not spec:
        return False
    return _matches_pixel(screen.pixel_stats(image, region), spec)


def _claimed_evidence_matches(image: screen.PngImage, button: dict[str, Any]) -> bool:
    """正向已领证据（例如 WorkBuddy 领后卡片上的绿色 Claimed 徽标）：任一命中即判已领。

    没有样本支撑的阈值不写进 profile；未配置/不命中时继续走主按钮区域规则。
    """
    for item in button.get("claimed_evidence") or []:
        if _pixel_rule_matches(image, item, STATE_CLAIMED):
            return True
    return False


def _requirements_met(image: screen.PngImage, button: dict[str, Any], key: str, state: str) -> bool:
    """``button[key]`` 列出的必要条件是否全部满足（每项 region/pixel[state] 规则都要命中）。

    必要条件是“正向锚点”：证明目标界面确实打开着（例如签到卡片头图、卡片内的绿色“100”），
    没有它，按钮区域的像素统计可能来自任何相似底色。未配置时视为满足（兼容旧 profile）。
    """
    requirements = button.get(key) or []
    for item in requirements:
        if not _pixel_rule_matches(image, item, state):
            return False
    return True


def _claimable_requirements_met(image: screen.PngImage, button: dict[str, Any]) -> bool:
    """可领像素/OCR 判定的必要条件（全部满足才算 claimable），防止把别的卡片/按钮当领取按钮盲点。"""
    return _requirements_met(image, button, "claimable_requirements", STATE_CLAIMABLE)


def _terminal_or_transient(text: str | None, text_spec: Any) -> str | None:
    """OCR 文本中的验证码/登录/已领取/名额用完/活动结束：任一出现即直接返回（优先级最高）。"""
    if not text:
        return None
    state = classify_text(text, text_spec)
    if state in NO_CLICK_STATES:
        return state
    return None


def _recognize_state(
    image: screen.PngImage,
    profile: dict[str, Any],
    backend: Any,
    langs: str,
) -> tuple[str | None, str, str | None]:
    """返回 (state, method, ocr_text)。OCR 可用时优先 OCR；无法判断再回退像素规则。

    像素识别的安全顺序：
    1. OCR 明确读到验证码/登录/已领取/名额用完/活动结束 → 直接返回（优先级最高，均不点击）；
    2. ``button.claimed_evidence`` 正向已领证据（实测样本校准的区域）命中 → claimed；
    3. OCR 读到可领 → claimable，但若配置了 ``button.claimable_requirements`` 则必须全部满足，
       否则 unknown（绝不盲点）；
    4. 主按钮区域像素匹配；若结果是 claimable 且配置了 ``button.claimable_requirements``，
       必须全部满足，否则降级为 unknown（绝不盲点）；若结果是 claimed 且配置了
       ``button.claimed_requirements``（界面已打开的正向锚点），不满足同样降级为 unknown，
       避免把关闭状态下的相似灰底误判为已领。
    """
    button = profile.get("button") or {}
    region = button.get("region")
    text_spec = button.get("text")
    pixel_spec = button.get("pixel") or {}
    text: str | None = None
    ocr_claimable: str | None = None
    if region is not None:
        text = backend.ocr_text(image, region, langs)
    if text is not None:
        state = _terminal_or_transient(text, text_spec)
        if state is not None:
            return state, "ocr", text
        if classify_text(text, text_spec) == STATE_CLAIMABLE:
            ocr_claimable = STATE_CLAIMABLE
    # 额外 OCR 区域（可选，例如整个弹窗）
    for extra in button.get("extra_ocr_regions") or []:
        extra_text = backend.ocr_text(image, extra, langs)
        if extra_text:
            state = _terminal_or_transient(extra_text, text_spec)
            if state is not None:
                return state, "ocr", extra_text
            if ocr_claimable is None and classify_text(extra_text, text_spec) == STATE_CLAIMABLE:
                ocr_claimable = STATE_CLAIMABLE
    # 正向已领证据优先于“黑按钮看起来可领”的像素匹配（2026-12-25 WorkBuddy 领取后
    # 轮播切到 Invite 卡片，原按钮区域变成黑色 Refer Now，曾被误判 claimable 导致 verify_failed）
    if _claimed_evidence_matches(image, button):
        method = "pixel_fallback" if text is not None else "pixel"
        return STATE_CLAIMED, method, text
    if ocr_claimable is not None:
        # OCR 读到“可领”同样要过必要条件（例如 WorkBuddy 轮播切到 Invite 卡片时不得判可领）
        if _claimable_requirements_met(image, button):
            return ocr_claimable, "ocr", text
        return None, "ocr", text
    if region is not None and pixel_spec:
        stats = screen.pixel_stats(image, region)
        state = classify_pixel(stats, pixel_spec)
        if state == STATE_CLAIMABLE and not _claimable_requirements_met(image, button):
            state = None  # 必要条件不满足 → unknown，绝不盲点
        if state == STATE_CLAIMED and not _requirements_met(image, button, "claimed_requirements", STATE_CLAIMED):
            state = None  # 界面未打开的正向锚点不满足 → unknown，不得把相似灰底判成已领
        method = "pixel_fallback" if text is not None else "pixel"
        return state, method, text
    return None, "unknown", text


def _check_login_or_captcha(
    image: screen.PngImage,
    profile: dict[str, Any],
    backend: Any,
    langs: str,
) -> tuple[str | None, str]:
    for state_key, spec_key in ((STATE_NEED_CAPTCHA, "captcha"), (STATE_NEED_LOGIN, "login")):
        spec = profile.get(spec_key)
        if not spec:
            continue
        region = spec.get("region")
        text: str | None = None
        if spec.get("text"):
            text = backend.ocr_text(image, region, langs)
            # 必须恰好是该状态才停下：登录/验证码区域里读到 Claim / Claimed / 名额用完等其它文案
            # 不能误判成未登录或验证码（旧实现用真值判断，任何可分类文本都会误停）。
            if text is not None and classify_text(text, {"need_captcha": (), "need_login": (), "claimed": (), "claimable": (), state_key: spec.get("text") or ()}) == state_key:
                return state_key, "ocr"
        pixel_spec = spec.get("pixel")
        if pixel_spec and region is not None:
            # OCR 已给出明确非该状态文本时不再用像素覆盖，避免误判；OCR 不可用/无文本时用像素
            if not text:
                stats = screen.pixel_stats(image, region)
                if _matches_pixel(stats, pixel_spec):
                    return state_key, "pixel"
    return None, ""


def navigation_width_guard(profile: dict[str, Any], width: int | float) -> dict[str, Any] | None:
    """检查窗口宽度是否仍在导航坐标校准范围内；偏离超过容差返回冲突信息，否则 None。

    Trae 2026-12-25 根因：导航相对坐标按 1812 宽校准，1045 宽时布局并非等比缩放
    （实测 1812 头像约 (613,17)、1045 现场头像约 (535,143)，Daily Check-in 菜单坐标未校准），
    若仍按宽度线性缩放（0.3383*1045≈354）会点偏。配置 ``navigation_guard`` 后，
    宽度明显偏离校准值即在执行任何导航点击前返回 unknown（不点击导航/领取）。
    """
    guard = profile.get("navigation_guard") if isinstance(profile, dict) else None
    if not isinstance(guard, dict):
        return None
    calibrated = guard.get("calibrated_width")
    if isinstance(calibrated, bool) or not isinstance(calibrated, (int, float)) or calibrated <= 0:
        return None
    tolerance = guard.get("max_width_deviation", 0.02)
    if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or tolerance < 0:
        tolerance = 0.02
    deviation = abs(float(width) - float(calibrated)) / float(calibrated)
    if deviation > float(tolerance):
        return {
            "calibrated_width": calibrated,
            "actual_width": width,
            "max_width_deviation": tolerance,
            "deviation": round(deviation, 4),
        }
    return None


def layout_guard_check(image: screen.PngImage, profile: dict[str, Any] | None) -> dict[str, Any] | None:
    """检查界面布局标识区域是否仍是导航校准时的布局；不符返回冲突信息，否则 None。

    Trae 2026-12-26 下午根因：窗口宽度已是 1812（宽度守卫放行），但客户端处于「IDE」布局，
    导航坐标 (613,17)→(500,143) 是按「SOLO」布局校准的，两次点击落在标题栏/编辑器正文，
    签到卡片未打开。宽度守卫识别不了布局模式；``profile.layout_guard`` 用一个实测的布局
    标识区域（左上角 SOLO/IDE 切换控件：SOLO 激活时为绿色胶囊）在**执行任何导航点击前**
    判定布局，不符即返回 unknown、不点击。未配置时不拦截。
    """
    guard = profile.get("layout_guard") if isinstance(profile, dict) else None
    if not isinstance(guard, dict):
        return None
    region = guard.get("region")
    spec = guard.get("pixel")
    if region is None or not spec:
        return None
    stats = screen.pixel_stats(image, region)
    if _matches_pixel(stats, spec):
        return None
    return {
        "expect": guard.get("expect", "calibrated layout"),
        "region": region,
        "stats": {key: round(value, 3) for key, value in stats.items() if key != "count"},
    }


# ---- 主流程 ------------------------------------------------------------------
def run_ui_claim(
    profile: dict[str, Any],
    *,
    adapter_id: str,
    adapter_name: str,
    dry_run: bool = False,
    screenshot_dir: str | os.PathLike[str] | None = None,
    display: str | None = None,
    launch: Callable[[], Any] | None = None,
    backend: Any | None = None,
    ocr: Any | None = None,
    budget_seconds: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> UiOutcome:
    """执行一次 UI 自动领取尝试；任何异常/不确定状态都安全停止且不重试。

    ``budget_seconds``（默认取 ``profile.budget_seconds``，再退回 ``DEFAULT_BUDGET_SECONDS``；<= 0 关闭）
    是从激活窗口到点击领取之间的时间预算：超预算即在**点击前**停止（``reason_code=timeout``），
    避免客户端卡顿时长时间占着锁与桌面。``clock`` 可注入以便离线测试。
    """
    result_dir = Path(screenshot_dir) if screenshot_dir else Path("data") / "screenshots"
    result_dir.mkdir(parents=True, exist_ok=True)
    backend = backend if backend is not None else X11Backend(display=display, ocr=ocr)
    detail: dict[str, Any] = {
        "adapter": adapter_id,
        "dry_run": dry_run,
        "screenshots": [],
        "actions": [],
        "method": None,
        "clicked": False,
        "attempts": 1,
    }
    if budget_seconds is None:
        budget_seconds = profile.get("budget_seconds", DEFAULT_BUDGET_SECONDS)
    budget = float(budget_seconds or 0)
    deadline = (clock() + budget) if budget > 0 else None
    if deadline is not None:
        detail["budget_seconds"] = budget

    def backend_error() -> str | None:
        probe = getattr(backend, "last_error", None)
        try:
            return probe() if callable(probe) else None
        except Exception:
            return None

    def stop(stage: str, code: str, message: str) -> UiOutcome:
        """结构化停止：写 ``reason_code``，调用方（reliability.classify_outcome）据此给出类别与可否重试。"""
        detail["reason_code"] = code
        return UiOutcome(STATE_ERROR, message, detail)

    def over_budget(stage: str) -> UiOutcome | None:
        if deadline is None or clock() <= deadline:
            return None
        return stop(stage, "timeout", f"{adapter_name} 本次流程超出时间预算 {budget:g} 秒（{stage}前），已停止且未继续点击")

    def shot(tag: str, win: screen.WindowInfo) -> screen.PngImage | None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        path = result_dir / f"{adapter_id}-{stamp}-{tag}.png"
        saved = backend.capture(path, win)
        if saved:
            detail["screenshots"].append(str(saved))
            return backend.read_png(Path(saved))
        detail.setdefault("capture_error", backend_error() or "capture_failed")
        return None

    missing = backend.missing_tools()
    if missing:
        detail["reason_code"] = "tool_missing"
        return UiOutcome(STATE_ERROR, f"缺少本机依赖：{', '.join(missing)}（需要 xdotool 与 scrot）", detail)

    win = backend.find_window(profile)
    detail["window"] = None
    if win is None:
        if launch is not None:
            try:
                launched = launch()
            except Exception as exc:  # 启动失败只报告，不重试
                detail["reason_code"] = "launch_failed"
                return UiOutcome(STATE_ERROR, f"未找到 {adapter_name} 窗口，启动失败：{exc}", detail)
            if launched is not None and getattr(launched, "ok", True) is False:
                detail["reason_code"] = "launch_failed"
                return UiOutcome(STATE_ERROR, f"未找到 {adapter_name} 窗口，启动失败：{getattr(launched, 'message', launched)}", detail)
            wait_seconds = float(profile.get("launch_wait", 8.0))
            deadline_launch = time.monotonic() + wait_seconds
            while time.monotonic() < deadline_launch:
                backend.sleep(0.5)
                win = backend.find_window(profile)
                if win is not None:
                    break
        if win is None:
            reason = backend_error()
            if reason == "timeout":
                detail["reason_code"] = "timeout"
                return UiOutcome(STATE_UNKNOWN, f"查找 {adapter_name} 窗口超时（xdotool 无响应），已停止且未点击；稍后可重试", detail)
            detail["reason_code"] = "window_not_found"
            return UiOutcome(STATE_UNKNOWN, f"未找到 {adapter_name} 窗口（请先手动打开客户端后再试）", detail)

    activated = backend.activate_maximize(win.id) or win
    win = activated
    detail["window"] = {"id": win.id, "title": win.title, "class": win.wm_class, "x": win.x, "y": win.y, "width": win.width, "height": win.height}
    backend.sleep(float(profile.get("after_activate_wait", 0.6)))

    langs = str((profile.get("ocr") or {}).get("langs", "eng"))
    pre = shot("pre", win)
    if pre is None:
        return stop("激活后截图", "timeout" if detail.get("capture_error") == "timeout" else "capture_failed", f"{adapter_name} 截图失败（scrot 未产出文件），已停止")
    pre_state, pre_method = _check_login_or_captcha(pre, profile, backend, langs)
    if pre_state == STATE_NEED_CAPTCHA:
        detail["method"] = pre_method
        return UiOutcome(STATE_NEED_CAPTCHA, f"{adapter_name} 出现验证码/人机验证，已立即停止（不绕过、不重试）", detail)
    if pre_state == STATE_NEED_LOGIN:
        detail["method"] = pre_method
        return UiOutcome(STATE_NEED_LOGIN, f"{adapter_name} 登录已失效/未登录，已立即停止（不重试，请手动登录）", detail)

    if profile.get("calibrated", True) is False:
        detail["calibrated"] = False
        return UiOutcome(
            STATE_UNKNOWN,
            f"{adapter_name} 的入口 profile 尚未实地校准（登录态下未完成验证），已停止且未导航/未点击，请校准后更新 ui_profile",
            detail,
        )

    def settle(state: str | None, method: str, ocr_text: str | None, prefix: str = "") -> UiOutcome:
        """把一次识别结果映射为“不点击”的终态（仅 claimable 由调用方继续处理）。"""
        detail["method"] = method
        if ocr_text is not None:
            detail["ocr_excerpt"] = ocr_text.strip()[:240]
        detail["recognized"] = state
        if state == STATE_NEED_CAPTCHA:
            return UiOutcome(STATE_NEED_CAPTCHA, f"{adapter_name} {prefix}出现验证码/人机验证，已立即停止（不绕过、不重试）", detail)
        if state == STATE_NEED_LOGIN:
            return UiOutcome(STATE_NEED_LOGIN, f"{adapter_name} {prefix}登录已失效/未登录，已立即停止（不重试，请手动登录）", detail)
        if state == STATE_CLAIMED:
            return UiOutcome(STATE_CLAIMED, f"{adapter_name} {prefix}识别为今日已领取，未点击（不重复领取）", detail)
        if state == STATE_SOLD_OUT:
            return UiOutcome(STATE_SOLD_OUT, f"{adapter_name} {prefix}识别为名额已用完/已抢完（sold_out），未点击、不重试", detail)
        if state == STATE_UNAVAILABLE:
            return UiOutcome(STATE_UNAVAILABLE, f"{adapter_name} {prefix}识别为活动已结束或暂不可领取（unavailable），未点击、不重试", detail)
        if state == STATE_RATE_LIMITED:
            return UiOutcome(STATE_RATE_LIMITED, f"{adapter_name} {prefix}识别为请求过于频繁/被限流（rate_limited），未点击、不重试，稍后可再试", detail)
        return UiOutcome(state or STATE_UNKNOWN, f"{adapter_name} {prefix}无法可靠识别领取状态（{state or 'unknown'}），已停止且未点击，请人工确认", detail)

    def window_moved(stage: str) -> UiOutcome | None:
        """点击前核对窗口几何：激活/最大化后窗口若被移动或缩放，相对坐标会点偏到别处 → 停止、不再点击。

        依赖后端可选的 ``window_geometry``（真实 X11 后端实现；离线测试后端可不实现）。
        读不到几何（窗口已关闭等）同样按不安全处理；xdotool 超时则标注 ``timeout``。
        """
        probe = getattr(backend, "window_geometry", None)
        if not callable(probe):
            return None
        try:
            current = probe(win.id)
        except Exception as exc:
            return stop(stage, "timeout" if backend_error() == "timeout" else "window_changed", f"{adapter_name} {stage}前无法确认窗口几何（{exc}），已停止且未继续点击")
        if current is None or (current.x, current.y, current.width, current.height) != (win.x, win.y, win.width, win.height):
            after = None if current is None else [current.x, current.y, current.width, current.height]
            detail["window_changed"] = {"before": [win.x, win.y, win.width, win.height], "after": after, "stage": stage}
            return stop(stage, "timeout" if backend_error() == "timeout" else "window_changed", f"{adapter_name} {stage}前窗口位置/尺寸已变化或窗口已关闭，已停止且未继续点击")
        return None

    # 已领前置识别（按适配器开启）：激活后的第一张截图若已显示“已领取”，连导航点击都不做。
    # 仅在配置了界面已打开的正向锚点（button.claimed_requirements）时启用，防止把未打开界面
    # 的相似底色当成已领（例如主界面左下角的浅色输入框）。
    button = profile.get("button") or {}
    if profile.get("pre_recognize_claimed") and (button.get("claimed_requirements") or []):
        pre_claim_state, pre_claim_method, pre_claim_text = _recognize_state(pre, profile, backend, langs)
        if pre_claim_state == STATE_CLAIMED:
            outcome = settle(pre_claim_state, pre_claim_method, pre_claim_text)
            outcome.message = f"{adapter_name} 激活后截图已显示今日已领取，未导航、未点击（不重复领取）"
            detail["pre_recognized"] = True
            return outcome

    nav_guard = navigation_width_guard(profile, win.width)
    if nav_guard is not None:
        detail["navigation_guard"] = nav_guard
        detail["method"] = "navigation_guard"
        detail["recognized"] = None
        return UiOutcome(
            STATE_UNKNOWN,
            f"{adapter_name} 窗口宽度 {win.width} 明显偏离导航校准宽度 {nav_guard['calibrated_width']}"
            "（布局非等比缩放，无法可靠缩放导航坐标），已停止且未点击任何导航/领取按钮；"
            "请将窗口最大化到校准宽度后重试",
            detail,
        )

    layout_guard = layout_guard_check(pre, profile)
    if layout_guard is not None:
        detail["layout_guard"] = layout_guard
        detail["method"] = "layout_guard"
        detail["recognized"] = None
        return UiOutcome(
            STATE_UNKNOWN,
            f"{adapter_name} 当前界面布局与导航校准布局不符（期望 {layout_guard['expect']}），"
            "已停止且未点击任何导航/领取按钮；请切换到校准时的布局后重试",
            detail,
        )

    # 导航步骤（全部为相对窗口比例；偏差超限时已在上方 guard 处停止，不会执行点击）
    for step in profile.get("steps") or []:
        action = step.get("action", "click")
        if action == "key":
            backend.key(str(step.get("key", "Escape")))
            detail["actions"].append({"action": "key", "key": step.get("key"), "desc": step.get("desc", "")})
        elif action == "click":
            moved = window_moved("导航点击")
            if moved is not None:
                return moved
            over = over_budget("导航点击")
            if over is not None:
                return over
            x, y = float(step["x"]), float(step["y"])
            abs_xy = backend.click(win, x, y)
            detail["actions"].append({"action": "click", "x": x, "y": y, "abs": list(abs_xy) if abs_xy else None, "desc": step.get("desc", "")})
        backend.sleep(float(step.get("wait", 0.5)))

    state_image = shot("state", win)
    if state_image is None:
        return stop("导航后截图", "timeout" if detail.get("capture_error") == "timeout" else "capture_failed", f"{adapter_name} 导航后截图失败，已停止")
    state, method, ocr_text = _recognize_state(state_image, profile, backend, langs)
    if state != STATE_CLAIMABLE:
        return settle(state, method, ocr_text)
    detail["method"] = method
    if ocr_text is not None:
        detail["ocr_excerpt"] = ocr_text.strip()[:240]
    detail["recognized"] = state

    # 识别为可领取
    center = button.get("center")
    region = button.get("region") or [0, 0, 1, 1]
    if not center or isinstance(center, dict):
        if isinstance(region, dict):
            # 锚定像素区域：用窗口尺寸解析成像素盒子，再换算为相对比例供后端点击
            box = screen.resolve_box(region, win.width, win.height)
            center = [((box[0] + box[2]) / 2.0) / win.width, ((box[1] + box[3]) / 2.0) / win.height]
        else:
            center = [(float(region[0]) + float(region[2])) / 2, (float(region[1]) + float(region[3])) / 2]
    detail["button_center"] = [float(center[0]), float(center[1])]
    if dry_run:
        return UiOutcome(STATE_WOULD_CLAIM, f"{adapter_name} 识别为可领取（dry-run，仅导航与识别，未点击）", detail)
    if profile.get("allow_claim_click", True) is False:
        # 适配器明确禁用自动点击（点击路径未校准/需要多步确认）：只报告，不点击
        detail["click_blocked"] = "allow_claim_click=false"
        return UiOutcome(STATE_WOULD_CLAIM, f"{adapter_name} 识别为可领取，但该适配器未启用自动点击（点击路径未校准），未点击", detail)

    # 点击前复核：重新截图识别，仍是可领取才点击。防止识别截图与点击之间界面变化
    # （WorkBuddy 轮播自动切到 Invite 卡片、Trae 签到卡片被关闭）时点到别的按钮。
    moved = window_moved("领取点击")
    if moved is not None:
        return moved
    if profile.get("preclick_recheck", True):
        recheck = shot("recheck", win)
        if recheck is None:
            return stop("点击前复核", "timeout" if detail.get("capture_error") == "timeout" else "capture_failed", f"{adapter_name} 点击前复核截图失败，已停止且未点击")
        recheck_state, recheck_method, recheck_text = _recognize_state(recheck, profile, backend, langs)
        detail["recheck_state"] = recheck_state
        if recheck_text is not None:
            detail["recheck_ocr_excerpt"] = recheck_text.strip()[:240]
        if recheck_state != STATE_CLAIMABLE:
            outcome = settle(recheck_state, recheck_method, None, prefix="点击前复核：")
            detail["method"], detail["recognized"] = method, state  # 保留首次识别结果，复核结果单独记录
            return outcome
        moved = window_moved("领取点击")
        if moved is not None:
            return moved

    # 单次点击 + 单次验证；不重试。点击前最后核对时间预算：超时则不点（未点击的停止可稍后重试）
    over = over_budget("领取点击")
    if over is not None:
        return over
    try:
        abs_xy = backend.click(win, float(center[0]), float(center[1]))
        detail["clicked"] = True
        detail["click_abs"] = list(abs_xy) if abs_xy else None
        detail["actions"].append({"action": "claim_click", "x": float(center[0]), "y": float(center[1]), "desc": "点击领取按钮"})
    except Exception as exc:
        return UiOutcome(STATE_ERROR, f"{adapter_name} 点击领取按钮失败：{exc}（未重试）", detail)
    backend.sleep(float(profile.get("verify_wait", 2.0)))

    after_image = shot("after", win)
    if after_image is None:
        detail["verified"] = False
        return UiOutcome(STATE_ERROR, f"{adapter_name} 已点击一次，但验证截图失败，未重试，请人工确认", detail)
    after_state, after_method, after_text = _recognize_state(after_image, profile, backend, langs)
    detail["verify_method"] = after_method
    detail["verify_state"] = after_state
    if after_text is not None:
        detail["ocr_excerpt"] = after_text.strip()[:240]
    if after_state == STATE_CLAIMED:
        detail["verified"] = True
        return UiOutcome(STATE_SUCCESS, f"{adapter_name} 已点击领取并验证按钮变为已领取", detail)
    detail["verified"] = False
    if after_state == STATE_NEED_CAPTCHA:
        return UiOutcome(STATE_NEED_CAPTCHA, f"{adapter_name} 点击后出现验证码/人机验证，已停止（不重试）", detail)
    if after_state == STATE_NEED_LOGIN:
        return UiOutcome(STATE_NEED_LOGIN, f"{adapter_name} 点击后登录失效，已停止（不重试）", detail)
    return UiOutcome(
        STATE_VERIFY_FAILED,
        f"{adapter_name} 已点击一次，但未能验证按钮变为已领取（{after_state or 'unknown'}），未重试，请人工确认",
        detail,
    )


__all__ = [
    "DEFAULT_BUDGET_SECONDS",
    "DEFAULT_TEXT_PATTERNS",
    "NO_CLICK_STATES",
    "STATE_CLAIMABLE",
    "STATE_CLAIMED",
    "STATE_ERROR",
    "STATE_NEED_CAPTCHA",
    "STATE_NEED_LOGIN",
    "STATE_RATE_LIMITED",
    "STATE_SOLD_OUT",
    "STATE_SUCCESS",
    "STATE_UNAVAILABLE",
    "STATE_UNKNOWN",
    "STATE_VERIFY_FAILED",
    "STATE_WOULD_CLAIM",
    "UiOutcome",
    "X11Backend",
    "classify_pixel",
    "classify_text",
    "layout_guard_check",
    "merge_profile",
    "navigation_width_guard",
    "run_ui_claim",
]
