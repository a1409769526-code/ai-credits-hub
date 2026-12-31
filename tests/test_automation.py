"""UI 自动领取层：文本分类、像素分类、相对坐标、已领不点、登录/验证码停止、dry-run、单次不重试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

try:
    from .helpers import discover
except ImportError:  # pragma: no cover
    from helpers import discover

discover()

from app import automation  # noqa: E402
from app.automation import (  # noqa: E402
    STATE_CLAIMED,
    STATE_CLAIMABLE,
    STATE_ERROR,
    STATE_NEED_CAPTCHA,
    STATE_NEED_LOGIN,
    STATE_SOLD_OUT,
    STATE_SUCCESS,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    STATE_VERIFY_FAILED,
    STATE_WOULD_CLAIM,
    UiOutcome,
    classify_pixel,
    classify_text,
    merge_profile,
    run_ui_claim,
)
from app.screen import PngImage, WindowInfo, pixel_stats, relative_box, relative_to_absolute, resolve_box  # noqa: E402

GRAY = (228, 229, 232)      # 已领按钮（浅灰底灰字）
GREEN = (20, 180, 90)       # 可领按钮（彩色）
MINI_BLUE = (80, 120, 220)  # 另一种彩色按钮
WHITE = (255, 255, 255)     # 无法判断（纯白）
LOGIN_GREEN = (40, 90, 60)  # 登录按钮（深色）


def solid(width: int, height: int, rgb: tuple[int, int, int]) -> PngImage:
    return PngImage(width, height, bytearray(bytes(rgb) * (width * height)))


PROFILE = {
    "calibrated": True,
    "window_classes": ["fake"],
    "after_activate_wait": 0,
    "verify_wait": 0,
    "steps": [
        {"action": "key", "key": "Escape", "wait": 0},
        {"action": "click", "x": 0.5, "y": 0.5, "wait": 0},
    ],
    "button": {
        "region": [0.4, 0.4, 0.6, 0.6],
        "center": [0.5, 0.5],
        "pixel": {
            "claimed": {"max_saturation": 0.10, "min_luminance": 0.80, "max_luminance": 0.98, "max_color_ratio": 0.15},
            "claimable": {"min_saturation": 0.22, "min_color_ratio": 0.20, "max_luminance": 0.95},
        },
    },
}


class FakeBackend:
    def __init__(self, *, state_image=None, pre_image=None, after_image=None, window=True, missing=None):
        self.state_image = state_image or solid(200, 100, GRAY)
        self.pre_image = pre_image or solid(200, 100, GRAY)
        self.after_image = after_image
        self.has_window = window
        self.missing = missing or []
        self.window = WindowInfo("42", "Fake", "fake", 10, 20, 1000, 800)
        self.clicks: list[tuple[float, float]] = []
        self.keys: list[str] = []
        self.sleeps: list[float] = []
        self.captures: list[Path] = []
        self.ocr_texts: dict[str, str] = {}
        self.ocr_calls: list[tuple[object, object]] = []
        self._tag = ""

    def missing_tools(self):
        return list(self.missing)

    def find_window(self, profile):
        return self.window if self.has_window else None

    def activate_maximize(self, window_id):
        return self.window

    def capture(self, path, win):
        self.captures.append(Path(path))
        return Path(path)

    def read_png(self, path):
        name = Path(path).name
        if name.endswith("-pre.png"):
            self._tag = "pre"
            return self.pre_image
        if name.endswith("-state.png"):
            self._tag = "state"
            return self.state_image
        if name.endswith("-after.png"):
            self._tag = "after"
            return self.after_image or self.state_image
        return self.state_image

    def ocr_text(self, image, region, langs):
        self.ocr_calls.append((image, region))
        return self.ocr_texts.get(self._tag)

    def click(self, win, rel_x, rel_y):
        self.clicks.append((rel_x, rel_y))
        return (win.x + round(rel_x * win.width), win.y + round(rel_y * win.height))

    def key(self, key):
        self.keys.append(key)

    def sleep(self, seconds):
        self.sleeps.append(seconds)


def _run(tmp: str, backend: FakeBackend, profile=None, **kwargs) -> UiOutcome:
    return run_ui_claim(
        profile or PROFILE,
        adapter_id="fake",
        adapter_name="Fake",
        screenshot_dir=Path(tmp) / "shots",
        backend=backend,
        **kwargs,
    )


class TextClassificationTests(unittest.TestCase):
    def test_claimed_patterns(self):
        for text in ("Claimed today", "Claimed", "Already claimed", "已领取", "今日已领", "已签到"):
            with self.subTest(text=text):
                self.assertEqual(classify_text(text), STATE_CLAIMED)

    def test_claimable_patterns(self):
        for text in ("Claim 100 credits daily", "Claim 100 Credits Daily", "Claim", "领取 100", "Daily Check-in", "代办签到"):
            with self.subTest(text=text):
                self.assertEqual(classify_text(text), STATE_CLAIMABLE)

    def test_login_and_captcha_patterns(self):
        for text in ("Sign in / Sign up", "Log in", "登录已过期", "请扫码登录"):
            with self.subTest(text=text):
                self.assertEqual(classify_text(text), STATE_NEED_LOGIN)
        for text in ("Please complete the captcha", "请输入验证码", "Verify you are human", "人机验证"):
            with self.subTest(text=text):
                self.assertEqual(classify_text(text), STATE_NEED_CAPTCHA)

    def test_priority_order(self):
        self.assertEqual(classify_text("Sign in\nClaimed today\nClaim"), STATE_NEED_LOGIN)
        self.assertEqual(classify_text("验证码\nSign in\nClaimed"), STATE_NEED_CAPTCHA)
        # 标题 Claim 100 daily + 按钮 Claimed today 同时出现 → 已领优先
        self.assertEqual(classify_text("Buddy Station\nClaim 100 credits daily\nClaimed today"), STATE_CLAIMED)
        self.assertEqual(classify_text("Daily check-in\nFree users earn 50 credits per check-in\nClaimed"), STATE_CLAIMED)

    def test_unknown_text_returns_none(self):
        for text in ("", "   ", None, "Welcome, my friend", "Settings Appearance Memory"):
            with self.subTest(text=text):
                self.assertIsNone(classify_text(text))

    def test_custom_patterns_override(self):
        self.assertEqual(classify_text("Received", {"claimed": ["received"]}), STATE_CLAIMED)


class PixelClassificationTests(unittest.TestCase):
    def setUp(self):
        self.spec = PROFILE["button"]["pixel"]

    def _stats(self, rgb):
        return pixel_stats(solid(200, 100, rgb), PROFILE["button"]["region"])

    def test_gray_button_is_claimed(self):
        self.assertEqual(classify_pixel(self._stats(GRAY), self.spec), STATE_CLAIMED)

    def test_colored_button_is_claimable(self):
        self.assertEqual(classify_pixel(self._stats(GREEN), self.spec), STATE_CLAIMABLE)
        self.assertEqual(classify_pixel(self._stats(MINI_BLUE), self.spec), STATE_CLAIMABLE)

    def test_white_or_unmatched_is_unknown(self):
        self.assertIsNone(classify_pixel(self._stats(WHITE), self.spec))
        self.assertIsNone(classify_pixel({"count": 0.0}, self.spec))

    def test_luminance_spread_and_dark_ratio_metrics(self):
        white = pixel_stats(solid(200, 100, WHITE), PROFILE["button"]["region"])
        self.assertEqual(white["luminance_std"], 0.0)
        self.assertEqual(white["dark_ratio"], 0.0)
        self.assertEqual(white["bright_ratio"], 1.0)
        row = bytes((24, 24, 24)) * 100 + bytes((248, 248, 248)) * 100
        img = PngImage(200, 100, bytearray(row * 100))
        mixed = pixel_stats(img, PROFILE["button"]["region"])
        self.assertGreater(mixed["luminance_std"], 0.4)
        self.assertAlmostEqual(mixed["dark_ratio"], 0.5, delta=0.05)
        self.assertAlmostEqual(mixed["bright_ratio"], 0.5, delta=0.05)
        self.assertIsNotNone(classify_pixel(mixed, {"claimable": {"min_dark_ratio": 0.35, "max_luminance": 0.62}}))


class CoordinateConversionTests(unittest.TestCase):
    def test_relative_box(self):
        self.assertEqual(relative_box([0.1, 0.2, 0.5, 0.6], 1000, 800), (100, 160, 500, 480))
        self.assertEqual(relative_box([-0.1, -0.1, 1.2, 1.2], 100, 100), (0, 0, 100, 100))

    def test_relative_point(self):
        info = WindowInfo("1", "T", "c", 100, 50, 800, 600)
        self.assertEqual(relative_to_absolute(info, 0.5, 0.25), (500, 200))
        self.assertEqual(relative_to_absolute(info, 0.0, 1.0), (100, 650))

    def test_resolve_box_anchored_pixels(self):
        self.assertEqual(resolve_box({"anchor": "bottom-left", "box": [160, -96, 256, -64]}, 1045, 679), (160, 583, 256, 615))
        self.assertEqual(resolve_box({"anchor": "bottom-left", "box": [160, -96, 256, -64]}, 1812, 679), (160, 583, 256, 615))
        self.assertEqual(resolve_box({"anchor": "top-center", "box": [163, 380, 243, 410]}, 1045, 727), (686, 380, 766, 410))
        self.assertEqual(resolve_box({"anchor": "top-center", "box": [163, 380, 243, 410]}, 1812, 727), (1069, 380, 1149, 410))
        self.assertEqual(resolve_box({"anchor": "top-right", "box": [-126, 304, -16, 335]}, 1812, 727), (1686, 304, 1796, 335))
        self.assertEqual(resolve_box({"anchor": "top-right", "box": [-126, 304, -16, 335]}, 1045, 727), (919, 304, 1029, 335))
        # 比例列表仍按原逻辑换算
        self.assertEqual(resolve_box([0.1, 0.2, 0.5, 0.6], 1000, 800), (100, 160, 500, 480))
        with self.assertRaises(ValueError):
            resolve_box({"anchor": "nope", "box": [0, 0, 1, 1]}, 100, 100)

    def test_merge_profile_overrides_nested_values(self):
        merged = merge_profile(PROFILE, {"button": {"center": [0.2, 0.3]}, "calibrated": False})
        self.assertEqual(merged["button"]["center"], [0.2, 0.3])
        self.assertEqual(merged["button"]["region"], PROFILE["button"]["region"])  # 未覆盖的保留
        self.assertFalse(merged["calibrated"])
        self.assertTrue(PROFILE["button"]["center"] == [0.5, 0.5])  # 默认 profile 不被修改


class RunUiClaimTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_claimed_state_does_not_click_claim_button(self):
        backend = FakeBackend(state_image=solid(200, 100, GRAY))
        outcome = _run(self.tmp.name, backend)
        self.assertEqual(outcome.state, STATE_CLAIMED)
        # 只有导航步骤里的 1 次点击，没有点击领取按钮（中心仍是 0.5,0.5 但只出现一次）
        self.assertEqual(len(backend.clicks), 1)
        self.assertFalse(outcome.detail["clicked"])
        self.assertEqual(outcome.detail["recognized"], STATE_CLAIMED)
        self.assertTrue(any(p.name.endswith("-state.png") for p in backend.captures))
        self.assertTrue(all(str(s).startswith(str(Path(self.tmp.name) / "shots")) for s in outcome.detail["screenshots"]))

    def test_unknown_state_never_clicks(self):
        backend = FakeBackend(state_image=solid(200, 100, WHITE))
        outcome = _run(self.tmp.name, backend)
        self.assertEqual(outcome.state, STATE_UNKNOWN)
        self.assertEqual(len(backend.clicks), 1)  # 仅导航点击
        self.assertFalse(outcome.detail["clicked"])

    def test_login_expired_stops_before_navigation(self):
        profile = merge_profile(
            PROFILE,
            {"login": {"region": [0.05, 0.7, 0.25, 0.85], "pixel": {"min_saturation": 0.20, "max_luminance": 0.55, "min_color_ratio": 0.50}}},
        )
        backend = FakeBackend(pre_image=solid(200, 100, LOGIN_GREEN))
        outcome = _run(self.tmp.name, backend, profile)
        self.assertEqual(outcome.state, STATE_NEED_LOGIN)
        self.assertEqual(backend.clicks, [])
        self.assertEqual(backend.keys, [])
        self.assertEqual(outcome.detail["attempts"], 1)

    def test_captcha_text_stops_immediately(self):
        profile = merge_profile(PROFILE, {"captcha": {"region": [0, 0, 1, 1], "text": ["captcha", "验证码"]}})
        backend = FakeBackend(pre_image=solid(200, 100, WHITE))
        backend.ocr_texts = {"pre": "Please complete the captcha"}
        outcome = _run(self.tmp.name, backend, profile)
        self.assertEqual(outcome.state, STATE_NEED_CAPTCHA)
        self.assertEqual(backend.clicks, [])
        self.assertEqual(outcome.detail["method"], "ocr")

    def test_ocr_claimed_text_does_not_click(self):
        backend = FakeBackend(state_image=solid(200, 100, WHITE))
        backend.ocr_texts = {"state": "Claimed today"}
        outcome = _run(self.tmp.name, backend)
        self.assertEqual(outcome.state, STATE_CLAIMED)
        self.assertEqual(outcome.detail["method"], "ocr")
        self.assertEqual(len(backend.clicks), 1)

    def test_dry_run_recognizes_claimable_without_claim_click(self):
        backend = FakeBackend(state_image=solid(200, 100, GREEN))
        outcome = _run(self.tmp.name, backend, dry_run=True)
        self.assertEqual(outcome.state, STATE_WOULD_CLAIM)
        self.assertTrue(outcome.detail["dry_run"])
        self.assertFalse(outcome.detail["clicked"])
        self.assertEqual(len(backend.clicks), 1)  # 只有导航点击

    def test_claim_success_clicks_once_and_verifies(self):
        backend = FakeBackend(state_image=solid(200, 100, GREEN), after_image=solid(200, 100, GRAY))
        outcome = _run(self.tmp.name, backend)
        self.assertEqual(outcome.state, STATE_SUCCESS)
        self.assertTrue(outcome.detail["clicked"])
        self.assertTrue(outcome.detail["verified"])
        self.assertEqual(len(backend.clicks), 2)  # 1 次导航 + 1 次领取
        self.assertEqual(outcome.detail["attempts"], 1)
        self.assertTrue(any(p.name.endswith("-after.png") for p in backend.captures))

    def test_verify_failure_does_not_retry(self):
        backend = FakeBackend(state_image=solid(200, 100, GREEN), after_image=solid(200, 100, GREEN))
        outcome = _run(self.tmp.name, backend)
        self.assertEqual(outcome.state, STATE_VERIFY_FAILED)
        self.assertTrue(outcome.detail["clicked"])
        self.assertFalse(outcome.detail["verified"])
        self.assertEqual(len(backend.clicks), 2)  # 仅单次领取点击，不重试
        self.assertEqual(outcome.detail["attempts"], 1)

    def test_uncalibrated_profile_stops_without_navigation(self):
        profile = merge_profile(PROFILE, {"calibrated": False})
        backend = FakeBackend(state_image=solid(200, 100, GREEN))
        outcome = _run(self.tmp.name, backend, profile)
        self.assertEqual(outcome.state, STATE_UNKNOWN)
        self.assertEqual(backend.clicks, [])
        self.assertFalse(outcome.detail.get("calibrated", True))

    def test_missing_tools_returns_error(self):
        backend = FakeBackend(missing=["tesseract", "scrot"])
        outcome = _run(self.tmp.name, backend)
        self.assertEqual(outcome.state, STATE_ERROR)
        self.assertIn("scrot", outcome.message)

    def test_missing_window_without_launch_is_unknown(self):
        backend = FakeBackend(window=False)
        outcome = _run(self.tmp.name, backend)
        self.assertEqual(outcome.state, STATE_UNKNOWN)
        self.assertEqual(backend.clicks, [])

    def test_anchored_button_region_clicks_resolved_center(self):
        profile = merge_profile(
            PROFILE,
            {
                "button": {
                    "region": {"anchor": "top-center", "box": [100, 200, 300, 400]},
                    "center": None,
                    "pixel": {
                        "claimed": {"max_saturation": 0.10, "min_luminance": 0.80, "max_luminance": 0.98, "max_color_ratio": 0.15},
                        "claimable": {"min_saturation": 0.22, "min_color_ratio": 0.20, "max_luminance": 0.95},
                    },
                }
            },
        )
        backend = FakeBackend(state_image=solid(1000, 800, GREEN), after_image=solid(1000, 800, GRAY))
        outcome = _run(self.tmp.name, backend, profile)
        self.assertEqual(outcome.state, STATE_SUCCESS)
        # 窗口 1000x800 + top-center 锚点：[100,200,300,400] → x 600..800, y 200..400 → 中心 (700,300) → (0.7,0.375)
        self.assertEqual(outcome.detail["button_center"], [0.7, 0.375])
        self.assertEqual(backend.clicks[-1], (0.7, 0.375))


class LoopHardeningTests(unittest.TestCase):
    """自动领取循环加固（2026-12-26）：终态不点击、OCR/像素必要条件、已领前置识别、布局守卫、点击前复核、几何核对。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_sold_out_and_unavailable_text_are_terminal_not_claimable(self):
        # ZCode 客户端字符串表：名额已用完 / 活动已结束。含“领取/claim”字样也不得判可领
        for text in ("Today's claim quota has been exhausted.", "今日领取名额已用完，请明天再来。", "今日领取名额已用完，欢迎下次再来。", "SOLD OUT"):
            with self.subTest(text=text):
                self.assertEqual(classify_text(text), STATE_SOLD_OUT)
        for text in ("This offer has ended or is unavailable.", "活动已结束或套餐暂不可领取。"):
            with self.subTest(text=text):
                self.assertEqual(classify_text(text), STATE_UNAVAILABLE)
        # 已领取 / 已抢完 的表述优先于其中的 claim / 领取 字样
        self.assertEqual(classify_text("You have already claimed this plan."), STATE_CLAIMED)
        self.assertEqual(classify_text("Claim"), STATE_CLAIMABLE)

    def test_sold_out_state_never_clicks(self):
        backend = FakeBackend(state_image=solid(200, 100, GREEN))
        backend.ocr_texts = {"state": "Today's claim quota has been exhausted."}
        outcome = _run(self.tmp.name, backend)
        self.assertEqual(outcome.state, STATE_SOLD_OUT)
        self.assertEqual(outcome.detail["recognized"], STATE_SOLD_OUT)
        self.assertEqual(len(backend.clicks), 1)  # 仅导航
        self.assertFalse(outcome.detail["clicked"])

    def test_ocr_claimable_still_requires_positive_requirements(self):
        # OCR 在按钮区读到“Claim”，但卡片锚点（必要条件）不满足 → unknown，绝不点击
        profile = merge_profile(PROFILE, {"button": {"text": {"claimable": ["claim"]}}})
        profile["button"]["claimable_requirements"] = [
            {"region": [0.0, 0.0, 0.2, 0.2], "pixel": {"claimable": {"min_green_ratio": 0.5}}}
        ]
        # 白底 + 绿色按钮区（[0.4,0.4,0.6,0.6]），左上角锚点区域没有绿色
        button_only = solid(200, 100, WHITE)
        for y in range(40, 60):
            button_only.pixels[y * 600 + 80 * 3 : y * 600 + 120 * 3] = bytes(GREEN) * 40
        backend = FakeBackend(state_image=button_only)
        backend.ocr_texts = {"state": "Claim"}
        outcome = _run(self.tmp.name, backend, profile)
        self.assertEqual(outcome.state, STATE_UNKNOWN)
        self.assertEqual(len(backend.clicks), 1)
        self.assertFalse(outcome.detail["clicked"])

    def test_ocr_claimable_passes_when_requirements_met(self):
        profile = merge_profile(PROFILE, {"button": {"text": {"claimable": ["claim"]}}})
        profile["button"]["claimable_requirements"] = [
            {"region": [0.45, 0.45, 0.55, 0.55], "pixel": {"claimable": {"min_green_ratio": 0.5}}}
        ]
        backend = FakeBackend(state_image=solid(200, 100, GREEN), after_image=solid(200, 100, GRAY))
        backend.ocr_texts = {"state": "Claim", "after": "Claimed today"}
        outcome = _run(self.tmp.name, backend, profile)
        self.assertEqual(outcome.state, STATE_SUCCESS)
        self.assertEqual(outcome.detail["method"], "ocr")

    def test_pixel_claimed_requires_claimed_requirements_anchor(self):
        # 按钮区是已领灰色，但“界面已打开”锚点不满足 → unknown（不得把相似灰底判成已领）
        profile = merge_profile(PROFILE, {})
        profile["button"]["claimed_requirements"] = [
            {"region": [0.0, 0.0, 0.2, 0.2], "pixel": {"claimed": {"min_dark_ratio": 0.8}}}
        ]
        backend = FakeBackend(state_image=solid(200, 100, GRAY), pre_image=solid(200, 100, WHITE))
        outcome = _run(self.tmp.name, backend, profile)
        self.assertEqual(outcome.state, STATE_UNKNOWN)
        # 锚点满足（左上角为深色界面头图）时才判已领
        combo = solid(200, 100, WHITE)
        stride = 200 * 3
        for y in range(0, 20):  # [0,0,0.2,0.2] → x 0..40, y 0..20
            combo.pixels[y * stride : y * stride + 40 * 3] = bytes((10, 10, 10)) * 40
        for y in range(40, 60):  # [0.4,0.4,0.6,0.6] → x 80..120, y 40..60
            combo.pixels[y * stride + 80 * 3 : y * stride + 120 * 3] = bytes(GRAY) * 40
        backend = FakeBackend(state_image=combo, pre_image=solid(200, 100, WHITE))
        outcome = _run(self.tmp.name, backend, profile)
        self.assertEqual(outcome.state, STATE_CLAIMED)

    def test_pre_recognize_claimed_short_circuits_without_navigation(self):
        profile = merge_profile(PROFILE, {"pre_recognize_claimed": True})
        profile["button"]["claimed_requirements"] = [
            {"region": [0.45, 0.45, 0.55, 0.55], "pixel": {"claimed": {"min_luminance": 0.8}}}
        ]
        backend = FakeBackend(state_image=solid(200, 100, GREEN), pre_image=solid(200, 100, GRAY))
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                backend.clicks.clear()
                outcome = _run(self.tmp.name, backend, profile, dry_run=dry_run)
                self.assertEqual(outcome.state, STATE_CLAIMED)
                self.assertEqual(backend.clicks, [])  # 零点击：不导航
                self.assertTrue(outcome.detail["pre_recognized"])
                self.assertEqual(len(outcome.detail["screenshots"]), 1)
                self.assertFalse(outcome.detail["clicked"])

    def test_pre_recognize_needs_anchor_and_only_for_claimed(self):
        # 没有配置 claimed_requirements 锚点时不做前置识别（旧流程照常导航）
        profile = merge_profile(PROFILE, {"pre_recognize_claimed": True})
        backend = FakeBackend(state_image=solid(200, 100, GREEN), pre_image=solid(200, 100, GRAY))
        outcome = _run(self.tmp.name, backend, profile, dry_run=True)
        self.assertEqual(outcome.state, STATE_WOULD_CLAIM)
        self.assertEqual(len(backend.clicks), 1)
        # pre 图是可领（绿）时前置识别不得当成已领：照常导航并识别
        profile = merge_profile(PROFILE, {"pre_recognize_claimed": True})
        profile["button"]["claimed_requirements"] = [
            {"region": [0.45, 0.45, 0.55, 0.55], "pixel": {"claimed": {"min_luminance": 0.8}}}
        ]
        backend = FakeBackend(state_image=solid(200, 100, GREEN), pre_image=solid(200, 100, GREEN))
        outcome = _run(self.tmp.name, backend, profile, dry_run=True)
        self.assertEqual(outcome.state, STATE_WOULD_CLAIM)
        self.assertEqual(len(backend.clicks), 1)

    def test_layout_guard_pure_function(self):
        image = solid(200, 100, WHITE)
        self.assertIsNone(automation.layout_guard_check(image, {}))
        self.assertIsNone(automation.layout_guard_check(image, {"layout_guard": {}}))
        self.assertIsNone(automation.layout_guard_check(image, {"layout_guard": {"region": [0, 0, 1, 1]}}))  # 无 pixel 规则
        guard = {"layout_guard": {"region": [0, 0, 0.5, 0.5], "pixel": {"min_green_ratio": 0.5}, "expect": "SOLO"}}
        info = automation.layout_guard_check(image, guard)
        self.assertEqual(info["expect"], "SOLO")
        self.assertLess(info["stats"]["green_ratio"], 0.5)
        self.assertIsNone(automation.layout_guard_check(solid(200, 100, GREEN), guard))

    def test_layout_guard_stops_before_navigation(self):
        profile = merge_profile(PROFILE, {"layout_guard": {"region": [0, 0, 1, 1], "pixel": {"min_green_ratio": 0.5}, "expect": "SOLO"}})
        backend = FakeBackend(state_image=solid(200, 100, GREEN), pre_image=solid(200, 100, WHITE))
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                backend.clicks.clear()
                outcome = _run(self.tmp.name, backend, profile, dry_run=dry_run)
                self.assertEqual(outcome.state, STATE_UNKNOWN)
                self.assertEqual(outcome.detail["method"], "layout_guard")
                self.assertEqual(outcome.detail["layout_guard"]["expect"], "SOLO")
                self.assertEqual(backend.clicks, [])  # 不点导航
                self.assertEqual(backend.keys, [])  # 连 Escape 也不发
                self.assertEqual(len(outcome.detail["screenshots"]), 1)

    def test_preclick_recheck_blocks_click_when_state_changes(self):
        class FlippingBackend(FakeBackend):
            def read_png(self, path):
                if Path(path).name.endswith("-recheck.png"):
                    return solid(200, 100, WHITE)  # 点击前界面变了：不再是可领
                return super().read_png(path)

        backend = FlippingBackend(state_image=solid(200, 100, GREEN), after_image=solid(200, 100, GRAY))
        outcome = _run(self.tmp.name, backend)
        self.assertEqual(outcome.state, STATE_UNKNOWN)
        self.assertFalse(outcome.detail["clicked"])
        self.assertIsNone(outcome.detail["recheck_state"])
        self.assertEqual(outcome.detail["recognized"], STATE_CLAIMABLE)
        self.assertEqual(len(backend.clicks), 1)  # 仅导航，没有领取点击
        self.assertIn("复核", outcome.message)
        self.assertTrue(any(p.name.endswith("-recheck.png") for p in backend.captures))

    def test_preclick_recheck_claimed_reports_claimed_without_click(self):
        class FlippingBackend(FakeBackend):
            def read_png(self, path):
                if Path(path).name.endswith("-recheck.png"):
                    return solid(200, 100, GRAY)
                return super().read_png(path)

        backend = FlippingBackend(state_image=solid(200, 100, GREEN))
        outcome = _run(self.tmp.name, backend)
        self.assertEqual(outcome.state, STATE_CLAIMED)
        self.assertFalse(outcome.detail["clicked"])

    def test_preclick_recheck_can_be_disabled_by_profile(self):
        class FlippingBackend(FakeBackend):
            def read_png(self, path):
                if Path(path).name.endswith("-recheck.png"):
                    return solid(200, 100, WHITE)
                return super().read_png(path)

        profile = merge_profile(PROFILE, {"preclick_recheck": False})
        backend = FlippingBackend(state_image=solid(200, 100, GREEN), after_image=solid(200, 100, GRAY))
        outcome = _run(self.tmp.name, backend, profile)
        self.assertEqual(outcome.state, STATE_SUCCESS)
        self.assertEqual(len(backend.clicks), 2)

    def test_allow_claim_click_false_never_clicks(self):
        profile = merge_profile(PROFILE, {"allow_claim_click": False})
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                backend = FakeBackend(state_image=solid(200, 100, GREEN), after_image=solid(200, 100, GRAY))
                outcome = _run(self.tmp.name, backend, profile, dry_run=dry_run)
                self.assertEqual(outcome.state, STATE_WOULD_CLAIM)
                self.assertFalse(outcome.detail["clicked"])
                self.assertEqual(len(backend.clicks), 1)  # 仅导航
                self.assertFalse(any(p.name.endswith("-after.png") for p in backend.captures))
                if not dry_run:
                    # 真实调用识别为可领也不点击：明确记录“自动点击已禁用”
                    self.assertEqual(outcome.detail["click_blocked"], "allow_claim_click=false")
                    self.assertIn("未启用自动点击", outcome.message)

    def test_window_geometry_change_blocks_clicks(self):
        class MovingBackend(FakeBackend):
            moved = False

            def window_geometry(self, window_id):
                if self.moved:
                    return WindowInfo("42", "Fake", "fake", 10, 20, 800, 600)
                return self.window

        backend = MovingBackend(state_image=solid(200, 100, GREEN), after_image=solid(200, 100, GRAY))
        outcome = _run(self.tmp.name, backend)
        self.assertEqual(outcome.state, STATE_SUCCESS)  # 几何未变：正常点击一次
        self.assertEqual(len(backend.clicks), 2)
        backend = MovingBackend(state_image=solid(200, 100, GREEN))
        backend.moved = True
        outcome = _run(self.tmp.name, backend)
        self.assertEqual(outcome.state, STATE_ERROR)
        self.assertEqual(backend.clicks, [])  # 连导航都不点
        self.assertEqual(outcome.detail["window_changed"]["after"], [10, 20, 800, 600])

    def test_window_geometry_unreadable_blocks_clicks(self):
        class GoneBackend(FakeBackend):
            def window_geometry(self, window_id):
                return None

        backend = GoneBackend(state_image=solid(200, 100, GREEN))
        outcome = _run(self.tmp.name, backend)
        self.assertEqual(outcome.state, STATE_ERROR)
        self.assertEqual(backend.clicks, [])

    def test_window_geometry_checked_again_between_recheck_and_click(self):
        # 复核通过后、点击前窗口才被移动：仍不得点击
        class LateMovingBackend(FakeBackend):
            def window_geometry(self, window_id):
                return self.window

            def read_png(self, path):
                if Path(path).name.endswith("-recheck.png"):
                    self.window = WindowInfo("42", "Fake", "fake", 10, 20, 800, 600)
                return super().read_png(path)

        backend = LateMovingBackend(state_image=solid(200, 100, GREEN), after_image=solid(200, 100, GRAY))
        outcome = _run(self.tmp.name, backend)
        self.assertEqual(outcome.state, STATE_ERROR)
        self.assertFalse(outcome.detail["clicked"])
        self.assertEqual(len(backend.clicks), 1)  # 仅导航


    def test_login_region_text_must_match_login_not_any_classifiable_text(self):
        # 回归：登录/验证码区域读到其它可分类文案（Claim / Claimed / 名额用完）不得误判为未登录或验证码。
        # OCR 只对登录区域（整窗）返回文本，按钮区域无文本 → 走像素规则正常完成。
        class LoginRegionOnlyBackend(FakeBackend):
            def ocr_text(self, image, region, langs):
                return self.ocr_texts.get(self._tag) if region == [0, 0, 1, 1] else None

        profile = merge_profile(PROFILE, {"login": {"region": [0, 0, 1, 1], "text": ["sign in", "登录"]}})
        for text in ("Claim 100 credits daily", "Claimed today", "Today's claim quota has been exhausted.", "今日领取名额已用完。"):
            with self.subTest(text=text):
                backend = LoginRegionOnlyBackend(state_image=solid(200, 100, GREEN), after_image=solid(200, 100, GRAY))
                backend.ocr_texts = {"pre": text}
                outcome = _run(self.tmp.name, backend, profile)
                self.assertEqual(outcome.state, STATE_SUCCESS)  # 不被误停，正常走完
                self.assertNotIn(outcome.state, (STATE_NEED_LOGIN, STATE_NEED_CAPTCHA))
        # 真的读到登录/验证码文案仍然立即停止
        for text, expected in (("Please sign in", STATE_NEED_LOGIN), ("请扫码登录", STATE_NEED_LOGIN), ("人机验证", STATE_NEED_CAPTCHA)):
            with self.subTest(text=text):
                profile = merge_profile(PROFILE, {"login": {"region": [0, 0, 1, 1], "text": ["sign in", "登录"]}, "captcha": {"region": [0, 0, 1, 1], "text": ["人机验证"]}})
                backend = LoginRegionOnlyBackend()
                backend.ocr_texts = {"pre": text}
                outcome = _run(self.tmp.name, backend, profile)
                self.assertEqual(outcome.state, expected)
                self.assertEqual(backend.clicks, [])


class AdapterMappingTests(unittest.TestCase):
    def test_ui_adapter_maps_outcomes(self):
        from app.adapters._ui import UiClaimAdapter
        from app.adapters.base import ClaimStatus

        class FakeUi(UiClaimAdapter):
            id = "fake-ui"
            name = "Fake UI"
            daily_amount = 1
            claim_steps = ("x",)
            ui_profile = PROFILE

        adapter = FakeUi()
        with tempfile.TemporaryDirectory() as tmp:
            backend = FakeBackend(state_image=solid(200, 100, GRAY))
            outcome = adapter.claim(screenshot_dir=tmp, backend=backend)
            self.assertIs(outcome.status, ClaimStatus.ALREADY_CLAIMED)
            self.assertEqual(outcome.detail["state"], STATE_CLAIMED)
            backend2 = FakeBackend(state_image=solid(200, 100, GREEN))
            outcome2 = adapter.claim(screenshot_dir=tmp, backend=backend2, dry_run=True)
            self.assertIs(outcome2.status, ClaimStatus.WOULD_CLAIM)

    def test_effective_profile_uses_tool_config_override(self):
        from app.adapters import get_adapter

        adapter = get_adapter("workbuddy")
        profile = adapter.effective_profile({"ui_profile": {"button": {"center": [0.2, 0.3]}}})
        self.assertEqual(profile["button"]["center"], [0.2, 0.3])
        self.assertEqual(profile["button"]["region"], adapter.ui_profile["button"]["region"])

    def test_builtin_profiles_are_relative_and_declare_calibration(self):
        from app.adapters import get_adapter

        for tool_id in ("workbuddy", "qoder-cn", "trae-cn"):
            with self.subTest(tool=tool_id):
                profile = get_adapter(tool_id).ui_profile
                self.assertIn("calibrated", profile)
                self.assertTrue(profile["window_classes"])
                self.assertTrue(profile["steps"])
                for x, y in [(0.5, 0.5)] + [(s.get("x", 0.5), s.get("y", 0.5)) for s in profile["steps"]]:
                    self.assertGreaterEqual(x, 0.0)
                    self.assertLessEqual(x, 1.0)
                    self.assertGreaterEqual(y, 0.0)
                    self.assertLessEqual(y, 1.0)
                region = profile["button"]["region"]
                if isinstance(region, dict):
                    # 固定像素布局：锚点 + 像素盒（允许负偏移表示从右/下边缘向内）
                    self.assertIn(region["anchor"], {"top-left", "top-center", "top-right", "center", "bottom-left", "bottom-center", "bottom-right"})
                    self.assertEqual(len(region["box"]), 4)
                    self.assertTrue(all(isinstance(v, (int, float)) for v in region["box"]))
                else:
                    self.assertEqual(len(region), 4)
                    self.assertTrue(all(0.0 <= v <= 1.0 for v in region))


if __name__ == "__main__":
    unittest.main()
