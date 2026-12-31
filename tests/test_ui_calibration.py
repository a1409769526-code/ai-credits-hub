"""离线回归：用保存的客户端截图样本验证像素状态分类与单次验证流程。

样本位置 tests/samples/（均为 data/screenshots 现场截图的副本，命名规则 <tool>-<截图日期>-<状态>[-<阶段>].png）：
- *-unclaimed.png：未领日实测的未领状态截图（WorkBuddy / Qoder CN / Trae CN）
- *-claimed.png / workbuddy-20261225-claimed-after.png：现场已领状态截图（三端）
- trae-cn-20261224-missed-nav.png / trae-cn-20261225-missed-nav*.png：导航未打开签到卡片的现场图
  （必须判 unknown，不得判 claimed/claimable）
- workbuddy-20261225-unclaimed.png：2026-12-25 10:10 自动点击前的未领现场（状态图，对应
  data/screenshots/workbuddy-20261225-021411-971721-state.png）
- workbuddy-20261225-claimed-after.png：2026-12-25 自动点击后 2s 的验证图（对应
  data/screenshots/workbuddy-20261225-021414-383009-after.png；卡片已切到 Invite 卡片，
  标题处出现绿色 Claimed 徽标）
- trae-cn-20261225-missed-nav-pre.png / -missed-nav.png：2026-12-25 Trae 自动 unknown 未点击的
  现场 pre/state 图（对应 data/screenshots/trae-cn-20261225-021425-633822-pre.png 与
  trae-cn-20261225-021428-562548-state.png；1045 宽布局未打开 Daily Check-in 卡片）

2026-12-27 发布前打码（见 SamplePrivacyRedactionTests）：样本会随仓库发布，而它们是真实客户端截图的副本。
  发布版只遮盖账号标识（头像 / 账号名 / 积分余额）与 Trae 对话正文（本地路径、项目内聊天内容），
  填充为周边底色；识别所用的像素区域（按钮盒、卡片锚点、SOLO 胶囊等）一律未改动。因此发布版样本
  与 data/screenshots 原图的 sha256 不再一致——data/screenshots 不入库，只有本机留存时才参与回归。

2026-12-26 新增（Trae 真实样本校准，均为当天已留在 data/screenshots 的原图副本）：
- trae-cn-20261226-unclaimed.png ← trae-cn-20261226-manual-unclaimed.png：最大化 1812x727「SOLO」布局，
  Daily check-in 卡片打开，黑色 “Check in” 按钮 → 必须识别为 claimable
- trae-cn-20261226-claimed.png ← trae-cn-20261226-manual-claimed.png：同布局，灰色 “Claimed” 按钮 → claimed
- trae-cn-20261226-ide-layout-pre.png / trae-cn-20261226-ide-layout.png ← 2026-12-26 06:54 dry-run 的
  pre/state 图：宽度已是 1812 但客户端为「IDE」布局，签到卡片未打开 → 必须 unknown，且布局守卫在
  导航前停止（零点击）
"""
from __future__ import annotations

import functools
import tempfile
import unittest
from pathlib import Path
from typing import Any

try:
    from .helpers import discover
except ImportError:  # pragma: no cover
    from helpers import discover

discover()

from app import automation, screen  # noqa: E402
from app.adapters import ClaimStatus, all_adapters, get_adapter  # noqa: E402
from app.automation import STATE_CLAIMABLE, STATE_CLAIMED, STATE_SUCCESS, STATE_WOULD_CLAIM  # noqa: E402
from app.screen import WindowInfo  # noqa: E402

SAMPLES = Path(__file__).resolve().parent / "samples"


@functools.lru_cache(maxsize=None)
def load_sample(filename: str) -> screen.PngImage:
    """解码一次样本并缓存（纯 Python 解码 1812x727 约 0.7s）。缓存对象视为只读：合成图一律用 mask_region 拷贝。"""
    return screen.read_png(SAMPLES / filename)


class NoOcrBackend:
    def ocr_text(self, image, region, langs):
        return None


def classify_sample(tool_id: str, filename: str):
    image = load_sample(filename)
    profile = get_adapter(tool_id).effective_profile()
    state, method, _ = automation._recognize_state(image, profile, NoOcrBackend(), "eng")
    return state, method


class SampleBackend(NoOcrBackend):
    """按 pre/state/recheck/after 阶段返回真实样本图片的离线后端（不调用 xdotool/scrot）。"""

    def __init__(self, *, pre: str, state: str, after: str | None = None, recheck: str | None = None, images: dict | None = None):
        self.images = {
            "pre": load_sample(pre),
            "state": load_sample(state),
            "after": load_sample(after) if after else None,
            "recheck": load_sample(recheck) if recheck else None,
        }
        self.static = images or {}  # 内存合成图（键为阶段名），优先于样本文件
        first = self.images["state"]
        self.window = WindowInfo("42", "Sample", "sample", 0, 0, first.width, first.height)
        self.clicks: list[tuple[float, float]] = []
        self.captures: list[Path] = []
        self.keys: list[str] = []
        self.geometry_changes = 0  # >0 时 window_geometry 返回变化后的几何（测试点击前几何核对）

    def missing_tools(self):
        return []

    def find_window(self, profile):
        return self.window

    def activate_maximize(self, window_id):
        return self.window

    def window_geometry(self, window_id):
        if self.geometry_changes:
            win = self.window
            return WindowInfo(win.id, win.title, win.wm_class, win.x, win.y, win.width - self.geometry_changes, win.height)
        return self.window

    def capture(self, path, win):
        self.captures.append(Path(path))
        return Path(path)

    def read_png(self, path):
        name = Path(path).name
        for tag in ("pre", "state", "recheck", "after"):
            if name.endswith(f"-{tag}.png"):
                if tag in self.static:
                    return self.static[tag]
                return self.images[tag] or self.images["state"]
        return self.images["state"]

    def click(self, win, rel_x, rel_y):
        self.clicks.append((rel_x, rel_y))
        return (win.x + round(rel_x * win.width), win.y + round(rel_y * win.height))

    def key(self, key):
        self.keys.append(key)

    def sleep(self, seconds):
        pass


def mask_region(image: screen.PngImage, region: dict, source: screen.PngImage) -> screen.PngImage:
    """测试合成：把 image 的指定区域替换成 source 同区域像素（用于移除领后徽标）。"""
    out = screen.PngImage(image.width, image.height, bytearray(image.pixels))
    x1, y1, x2, y2 = screen.resolve_box(region, image.width, image.height)
    stride = image.width * 3
    for y in range(y1, y2):
        start = y * stride + x1 * 3
        out.pixels[start : start + (x2 - x1) * 3] = source.pixels[start : start + (x2 - x1) * 3]
    return out


def run_offline(adapter, backend, *, dry_run: bool):
    """用离线后端跑一次完整 claim 流程（截图写入临时目录，不触碰 xdotool/scrot）。"""
    with tempfile.TemporaryDirectory() as tmp:
        return adapter.claim(dry_run=dry_run, screenshot_dir=tmp, backend=backend)


# Trae 全部留存样本的期望识别结果（2026-12-26 用校准后的 profile 离线逐张核对）。
# 键为 tests/samples 内的文件名；None = 必须 unknown（绝不判 claimed/claimable）。
TRAE_EXPECTED = {
    "trae-cn-20261224-claimed.png": STATE_CLAIMED,
    "trae-cn-20261224-missed-nav.png": None,
    "trae-cn-20261225-missed-nav.png": None,
    "trae-cn-20261225-missed-nav-pre.png": None,
    "trae-cn-20261226-unclaimed.png": STATE_CLAIMABLE,
    "trae-cn-20261226-claimed.png": STATE_CLAIMED,
    "trae-cn-20261226-ide-layout-pre.png": None,
    "trae-cn-20261226-ide-layout.png": None,
}
# data/screenshots 中其余 Trae 现场图（该目录不入库，存在时才参与回归）
TRAE_FIELD_EXPECTED = {
    "trae-cn-20261223-052511-126434-pre.png": STATE_CLAIMED,
    "trae-cn-20261223-052514-539110-state.png": STATE_CLAIMED,
    "trae-cn-20261223-052545-193949-pre.png": STATE_CLAIMED,
    "trae-cn-20261223-052548-635619-state.png": STATE_CLAIMED,
    "trae-cn-20261223-053237-755388-pre.png": STATE_CLAIMED,
    "trae-cn-20261223-053240-981353-state.png": None,
    "trae-cn-20261224-021252-319360-pre.png": None,
    "trae-cn-20261224-021255-503529-state.png": None,
    "trae-cn-20261224-051133-436837-pre.png": STATE_CLAIMED,
    "trae-cn-20261224-051136-629795-state.png": STATE_CLAIMED,
    "trae-cn-20261225-021425-633822-pre.png": None,
    "trae-cn-20261225-021428-562548-state.png": None,
    "trae-cn-20261225-142454-810788-pre.png": None,
    "trae-cn-20261225-142458-110169-state.png": STATE_CLAIMED,
    "trae-cn-20261226-021803-083468-pre.png": None,
    "trae-cn-20261226-065453-887961-pre.png": None,
    "trae-cn-20261226-065457-218871-state.png": None,
    "trae-cn-20261226-manual-claimed.png": STATE_CLAIMED,
    "trae-cn-20261226-manual-unclaimed.png": STATE_CLAIMABLE,
    # 2026-12-27 首个未领日活体全自动成功（1811x679，最大化 +「SOLO」布局 + 隐藏终端面板）的现场图：
    # pre 卡片未打开 → unknown；state / recheck 黑色 Check in → claimable；after 灰色 Claimed → claimed
    "trae-cn-20261227-044028-773208-pre.png": None,
    "trae-cn-20261227-044032-082566-state.png": STATE_CLAIMABLE,
    "trae-cn-20261227-044032-794707-recheck.png": STATE_CLAIMABLE,
    "trae-cn-20261227-044035-601202-after.png": STATE_CLAIMED,
}
FIELD_SCREENSHOTS = Path(__file__).resolve().parent.parent / "data" / "screenshots"


class ScreenshotRegressionTests(unittest.TestCase):
    def test_workbuddy_unclaimed_is_claimable(self):
        state, method = classify_sample("workbuddy", "workbuddy-20261224-unclaimed.png")
        self.assertEqual(method, "pixel")
        self.assertEqual(state, STATE_CLAIMABLE)

    def test_workbuddy_claimed_is_claimed(self):
        state, method = classify_sample("workbuddy", "workbuddy-20261224-claimed.png")
        self.assertEqual(method, "pixel")
        self.assertEqual(state, STATE_CLAIMED)

    def test_workbuddy_20261225_unclaimed_is_claimable(self):
        state, method = classify_sample("workbuddy", "workbuddy-20261225-unclaimed.png")
        self.assertEqual(method, "pixel")
        self.assertEqual(state, STATE_CLAIMABLE)

    def test_workbuddy_20261225_after_claim_is_claimed(self):
        # 2026-12-25 根因回归：点击后轮播切到 Invite 卡片，主按钮区域是黑色 Refer Now，
        # 旧规则会误判 claimable；新增的正向 Claimed 徽标证据必须判 claimed。
        state, method = classify_sample("workbuddy", "workbuddy-20261225-claimed-after.png")
        self.assertEqual(method, "pixel")
        self.assertEqual(state, STATE_CLAIMED)

    def test_workbuddy_invite_card_without_badge_is_unknown(self):
        # 合成负样本：领后 Invite 卡片若没有绿色 Claimed 徽标，主按钮区仍像 claimable，
        # 但缺少绿色“100”必要条件 → 必须 unknown，绝不盲点 Refer Now。
        after = load_sample("workbuddy-20261225-claimed-after.png")
        unclaimed = load_sample("workbuddy-20261225-unclaimed.png")
        profile = get_adapter("workbuddy").effective_profile()
        badge_region = profile["button"]["claimed_evidence"][0]["region"]
        masked = mask_region(after, badge_region, unclaimed)
        state, method, _ = automation._recognize_state(masked, profile, NoOcrBackend(), "eng")
        self.assertEqual(method, "pixel")
        self.assertIsNone(state)

    def test_qoder_unclaimed_is_claimable(self):
        state, method = classify_sample("qoder-cn", "qoder-cn-20261224-unclaimed.png")
        self.assertEqual(method, "pixel")
        self.assertEqual(state, STATE_CLAIMABLE)

    def test_qoder_claimed_is_claimed(self):
        state, method = classify_sample("qoder-cn", "qoder-cn-20261224-claimed.png")
        self.assertEqual(method, "pixel")
        self.assertEqual(state, STATE_CLAIMED)

    def test_trae_claimed_is_claimed(self):
        state, method = classify_sample("trae-cn", "trae-cn-20261224-claimed.png")
        self.assertEqual(method, "pixel")
        self.assertEqual(state, STATE_CLAIMED)

    def test_trae_missed_nav_is_unknown_not_claimed(self):
        # 旧逻辑把右栏灰底误判为 claimed；新规则必须多重拒绝（亮度/色偏/对比度）→ unknown
        state, method = classify_sample("trae-cn", "trae-cn-20261224-missed-nav.png")
        self.assertEqual(method, "pixel")
        self.assertNotEqual(state, STATE_CLAIMED)
        self.assertNotEqual(state, STATE_CLAIMABLE)
        self.assertIsNone(state)

    def test_trae_20261225_missed_nav_samples_are_unknown(self):
        # 2026-12-25 未领现场图实际未打开签到卡片（1045 宽 + 导航偏离头像），没有可领按钮样本；
        # 不能据此编造 claimable 阈值，两张现场图必须判 unknown（绝不判 claimed/claimable）。
        for filename in ("trae-cn-20261225-missed-nav-pre.png", "trae-cn-20261225-missed-nav.png"):
            with self.subTest(sample=filename):
                state, method = classify_sample("trae-cn", filename)
                self.assertEqual(method, "pixel")
                self.assertIsNone(state)

    def test_trae_20261226_real_unclaimed_sample_is_claimable(self):
        # 2026-12-26 真实未领样本：黑底白字 “Check in” 按钮 + 卡片打开锚点命中 → claimable
        state, method = classify_sample("trae-cn", "trae-cn-20261226-unclaimed.png")
        self.assertEqual(method, "pixel")
        self.assertEqual(state, STATE_CLAIMABLE)

    def test_trae_20261226_real_claimed_sample_is_claimed(self):
        state, method = classify_sample("trae-cn", "trae-cn-20261226-claimed.png")
        self.assertEqual(method, "pixel")
        self.assertEqual(state, STATE_CLAIMED)

    def test_trae_20261226_ide_layout_samples_are_unknown(self):
        # 2026-12-26 06:54 dry-run 现场：宽度已是 1812 但客户端为「IDE」布局，签到卡片未打开
        for filename in ("trae-cn-20261226-ide-layout-pre.png", "trae-cn-20261226-ide-layout.png"):
            with self.subTest(sample=filename):
                state, method = classify_sample("trae-cn", filename)
                self.assertEqual(method, "pixel")
                self.assertIsNone(state)

    def test_trae_placeholder_colored_rule_is_gone(self):
        # 旧的“高饱和彩色 = 可领”是没有样本支撑的占位规则；真实未领按钮是黑色。规则已删除：
        # 任意纯色/高饱和按钮都不得判 claimable（unknown 不盲点）。
        image = screen.PngImage(1045, 727, bytearray(bytes((20, 200, 160)) * (1045 * 727)))
        profile = get_adapter("trae-cn").effective_profile()
        state, method, _ = automation._recognize_state(image, profile, NoOcrBackend(), "eng")
        self.assertEqual(method, "pixel")
        self.assertIsNone(state)


class TraeCalibration20261226Tests(unittest.TestCase):
    """2026-12-26 真实样本校准的离线回归：阈值来源、锚点必要条件、全量样本逐张核对。"""

    @classmethod
    def setUpClass(cls):
        cls.adapter = get_adapter("trae-cn")
        cls.profile = cls.adapter.effective_profile()
        cls.button = cls.profile["button"]
        cls.anchor = cls.button["claimable_requirements"][0]
        cls.unclaimed = load_sample("trae-cn-20261226-unclaimed.png")
        cls.claimed = load_sample("trae-cn-20261226-claimed.png")
        cls.ide = load_sample("trae-cn-20261226-ide-layout-pre.png")

    def test_samples_are_maximized_1812x727(self):
        for image in (self.unclaimed, self.claimed, self.ide):
            self.assertEqual((image.width, image.height), (1812, 727))

    def test_measured_button_pixels_match_documented_calibration(self):
        # 阈值来源：未领黑按钮与已领灰按钮的实测统计（见 trae_cn.py 校准记录）
        box = self.button["region"]
        unclaimed = screen.pixel_stats(self.unclaimed, box)
        claimed = screen.pixel_stats(self.claimed, box)
        self.assertAlmostEqual(unclaimed["mean_luminance"], 0.335, delta=0.0006)
        self.assertAlmostEqual(unclaimed["luminance_std"], 0.251, delta=0.0006)
        self.assertAlmostEqual(unclaimed["dark_ratio"], 0.823, delta=0.0006)
        self.assertAlmostEqual(claimed["mean_luminance"], 0.833, delta=0.0006)
        self.assertAlmostEqual(claimed["luminance_std"], 0.058, delta=0.0006)
        self.assertEqual(automation.classify_pixel(unclaimed, self.button["pixel"]), STATE_CLAIMABLE)
        self.assertEqual(automation.classify_pixel(claimed, self.button["pixel"]), STATE_CLAIMED)

    def test_card_open_anchor_separates_open_and_closed_card(self):
        anchor = self.anchor["region"]
        for image in (self.unclaimed, self.claimed):  # 卡片打开：头图深色 + 彩色图形
            stats = screen.pixel_stats(image, anchor)
            self.assertGreaterEqual(stats["dark_ratio"], 0.93)
            self.assertGreaterEqual(stats["color_ratio"], 0.78)  # 实测 0.78965
            self.assertLessEqual(stats["bright_ratio"], 0.01)
        stats = screen.pixel_stats(self.ide, anchor)  # 卡片未打开：编辑器浅色背景
        self.assertLessEqual(stats["dark_ratio"], 0.05)
        self.assertLessEqual(stats["color_ratio"], 0.001)

    def test_black_button_without_open_card_is_unknown(self):
        # 合成负样本：未领样本的按钮区仍是黑色 “Check in”，但把卡片头图换成未打开卡片的像素
        # → 锚点不满足，必须 unknown（绝不因为“这里有一块黑色”就盲点）。
        masked = mask_region(self.unclaimed, self.anchor["region"], self.ide)
        state, method, _ = automation._recognize_state(masked, self.profile, NoOcrBackend(), "eng")
        self.assertEqual(method, "pixel")
        self.assertIsNone(state)

    def test_claimed_button_pixels_without_open_card_is_unknown(self):
        # 合成负样本：IDE 布局图里把按钮区换成已领样本的真实灰色 Claimed 像素（按钮规则必然命中），
        # 但卡片并未打开 → 必须 unknown，不得判 claimed（2026-12-24 右栏灰底误判已领的根因兜底）。
        masked = mask_region(self.ide, self.button["region"], self.claimed)
        state, method, _ = automation._recognize_state(masked, self.profile, NoOcrBackend(), "eng")
        self.assertEqual(method, "pixel")
        self.assertIsNone(state)

    def test_every_curated_sample_classifies_as_measured(self):
        for filename, expected in TRAE_EXPECTED.items():
            with self.subTest(sample=filename):
                state, method = classify_sample("trae-cn", filename)
                self.assertEqual(method, "pixel")
                self.assertEqual(state, expected)

    def test_every_field_screenshot_classifies_as_measured_when_present(self):
        # data/screenshots 不入库；存在时逐张回归（2026-12-26 离线核对结果）
        checked = 0
        for filename, expected in TRAE_FIELD_EXPECTED.items():
            path = FIELD_SCREENSHOTS / filename
            if not path.is_file():
                continue
            with self.subTest(sample=filename):
                state, method = classify_sample("trae-cn", f"../../data/screenshots/{filename}")
                self.assertEqual(method, "pixel")
                self.assertEqual(state, expected)
            checked += 1
        # 本机留存了全部现场图时必须全部参与回归
        if (FIELD_SCREENSHOTS / "trae-cn-20261226-manual-unclaimed.png").is_file():
            self.assertEqual(checked, len(TRAE_FIELD_EXPECTED))

    def test_claimable_thresholds_stay_inside_measured_envelope(self):
        # 可领阈值必须由真实样本支撑：每个区间都包含实测值，且不与已领/负样本相容
        spec = self.button["pixel"]["claimable"]
        stats = screen.pixel_stats(self.unclaimed, self.button["region"])
        for key, low, high in (
            ("mean_luminance", "min_luminance", "max_luminance"),
            ("luminance_std", "min_luminance_std", "max_luminance_std"),
            ("mean_saturation", "min_saturation", "max_saturation"),
            ("color_ratio", "min_color_ratio", "max_color_ratio"),
            ("dark_ratio", "min_dark_ratio", "max_dark_ratio"),
            ("bright_ratio", "min_bright_ratio", "max_bright_ratio"),
        ):
            if low in spec:
                self.assertGreaterEqual(stats[key], spec[low], key)
            if high in spec:
                self.assertLessEqual(stats[key], spec[high], key)
        # 已领灰按钮与全部浅色负样本都不落入可领亮度带
        self.assertLess(spec["max_luminance"], screen.pixel_stats(self.claimed, self.button["region"])["mean_luminance"])
        self.assertLess(spec["max_luminance"], screen.pixel_stats(self.ide, self.button["region"])["mean_luminance"])

    def test_layout_guard_region_matches_solo_and_rejects_ide(self):
        guard = self.profile["layout_guard"]
        solo = load_sample("trae-cn-20261225-missed-nav-pre.png")  # 1045 宽但仍是 SOLO 布局
        self.assertIsNone(automation.layout_guard_check(self.unclaimed, self.profile))
        self.assertIsNone(automation.layout_guard_check(self.claimed, self.profile))
        self.assertIsNone(automation.layout_guard_check(solo, self.profile))
        info = automation.layout_guard_check(self.ide, self.profile)
        self.assertIsNotNone(info)
        self.assertIn("SOLO", info["expect"])
        self.assertEqual(automation.layout_guard_check(self.ide, {}), None)  # 未配置不拦截
        self.assertEqual(automation.layout_guard_check(self.ide, {"layout_guard": {}}), None)


class SampleFlowRegressionTests(unittest.TestCase):
    def test_workbuddy_20261225_claim_succeeds_and_verifies_once(self):
        # 复现 2026-12-25 故障：未领→点击一次→领后 2s 图必须验证为 claimed → success。
        adapter = get_adapter("workbuddy")
        backend = SampleBackend(
            pre="workbuddy-20261225-unclaimed.png",
            state="workbuddy-20261225-unclaimed.png",
            after="workbuddy-20261225-claimed-after.png",
        )
        with tempfile.TemporaryDirectory() as tmp:
            outcome = adapter.claim(dry_run=False, screenshot_dir=tmp, backend=backend)
        self.assertIs(outcome.status, ClaimStatus.SUCCESS)
        self.assertTrue(outcome.detail["clicked"])
        self.assertTrue(outcome.detail["verified"])
        self.assertEqual(outcome.detail["attempts"], 1)
        # 导航 3 步点击 + 1 次领取点击 = 4；不重试
        self.assertEqual(len(backend.clicks), 4)
        state_clicks = [c for c in backend.clicks if c == tuple(outcome.detail["button_center"])]
        self.assertEqual(len(state_clicks), 1)

    def test_workbuddy_dry_run_unclaimed_is_would_claim_without_claim_click(self):
        adapter = get_adapter("workbuddy")
        backend = SampleBackend(
            pre="workbuddy-20261225-unclaimed.png",
            state="workbuddy-20261225-unclaimed.png",
            after="workbuddy-20261225-claimed-after.png",
        )
        with tempfile.TemporaryDirectory() as tmp:
            outcome = adapter.claim(dry_run=True, screenshot_dir=tmp, backend=backend)
        self.assertIs(outcome.status, ClaimStatus.WOULD_CLAIM)
        self.assertFalse(outcome.detail["clicked"])
        center = tuple(outcome.detail["button_center"])
        self.assertNotIn(center, backend.clicks)

    def test_workbuddy_claimed_dry_run_maps_already_claimed_without_click(self):
        adapter = get_adapter("workbuddy")
        backend = SampleBackend(
            pre="workbuddy-20261224-claimed.png",
            state="workbuddy-20261224-claimed.png",
        )
        with tempfile.TemporaryDirectory() as tmp:
            outcome = adapter.claim(dry_run=True, screenshot_dir=tmp, backend=backend)
        self.assertIs(outcome.status, ClaimStatus.ALREADY_CLAIMED)
        self.assertFalse(outcome.detail["clicked"])
        self.assertEqual(len(backend.clicks), 3)  # 仅 3 步导航点击

    def test_trae_claimed_maps_already_claimed_with_zero_clicks(self):
        # 已领前置识别：激活后的首张截图已显示 Claimed 且卡片打开锚点命中 → already_claimed，
        # dry-run 与真实调用都连导航点击都不做（零点击，绝不重复领取）。
        adapter = get_adapter("trae-cn")
        for dry_run in (True, False):
            for sample in ("trae-cn-20261224-claimed.png", "trae-cn-20261226-claimed.png"):
                with self.subTest(dry_run=dry_run, sample=sample):
                    backend = SampleBackend(pre=sample, state=sample)
                    outcome = run_offline(adapter, backend, dry_run=dry_run)
                    self.assertIs(outcome.status, ClaimStatus.ALREADY_CLAIMED)
                    self.assertFalse(outcome.detail["clicked"])
                    self.assertEqual(backend.clicks, [])  # 零点击：不导航
                    self.assertEqual(outcome.detail["actions"], [])
                    self.assertTrue(outcome.detail["pre_recognized"])
                    self.assertEqual(len(outcome.detail["screenshots"]), 1)  # 仅 pre 图
                    self.assertEqual(outcome.detail["attempts"], 1)

    def test_trae_claimed_recognized_after_navigation_never_clicks(self):
        # pre 图卡片未打开（unknown，不触发前置识别）→ 导航后卡片打开且已领 → already_claimed，不点领取。
        # 合成 pre：IDE 布局图的 SOLO 切换控件换成已领样本的绿色胶囊（布局守卫放行），卡片仍未打开。
        adapter = get_adapter("trae-cn")
        claimed = load_sample("trae-cn-20261226-claimed.png")
        closed = load_sample("trae-cn-20261226-ide-layout-pre.png")
        pre = mask_region(closed, adapter.ui_profile["layout_guard"]["region"], claimed)
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                backend = SampleBackend(pre="trae-cn-20261226-ide-layout-pre.png", state="trae-cn-20261226-claimed.png", images={"pre": pre})
                outcome = run_offline(adapter, backend, dry_run=dry_run)
                self.assertIs(outcome.status, ClaimStatus.ALREADY_CLAIMED)
                self.assertFalse(outcome.detail["clicked"])
                self.assertNotIn("pre_recognized", outcome.detail)
                abs_clicks = [screen.relative_to_absolute(backend.window, x, y) for x, y in backend.clicks]
                self.assertEqual(abs_clicks, [(613, 17), (500, 143)])  # 仅 2 步导航，无领取点击


class TraeFlowHardeningTests(unittest.TestCase):
    """Trae 2026-12-26 校准后的完整离线流程：真实未领样本只点一次、布局守卫、unknown 绝不盲点、点击前复核。"""

    UNCLAIMED = "trae-cn-20261226-unclaimed.png"
    CLAIMED = "trae-cn-20261226-claimed.png"
    IDE_PRE = "trae-cn-20261226-ide-layout-pre.png"
    IDE_STATE = "trae-cn-20261226-ide-layout.png"
    # 按钮盒 top-right [-126,304,-16,335] 在 1812x727 下的中心（领取点击应落在这里，且只落一次）
    CLAIM_ABS = (1741, 320)

    def setUp(self):
        self.adapter = get_adapter("trae-cn")
        self.pill = self.adapter.ui_profile["layout_guard"]["region"]

    def _solo_pre_backend(self, **kwargs):
        """pre 图：IDE 布局图换上 SOLO 绿色胶囊（宽度与布局守卫都放行），卡片未打开。"""
        backend = SampleBackend(pre=self.IDE_PRE, **kwargs)
        backend.images["pre"] = mask_region(backend.images["pre"], self.pill, backend.images["state"])
        return backend

    def test_real_unclaimed_sample_claims_once_and_verifies(self):
        backend = self._solo_pre_backend(state=self.UNCLAIMED, after=self.CLAIMED)
        outcome = run_offline(self.adapter, backend, dry_run=False)
        self.assertIs(outcome.status, ClaimStatus.SUCCESS)
        self.assertTrue(outcome.detail["clicked"])
        self.assertTrue(outcome.detail["verified"])
        self.assertEqual(outcome.detail["recognized"], STATE_CLAIMABLE)
        self.assertEqual(outcome.detail["verify_state"], STATE_CLAIMED)
        self.assertEqual(outcome.detail["recheck_state"], STATE_CLAIMABLE)
        self.assertEqual(outcome.detail["attempts"], 1)
        abs_clicks = [screen.relative_to_absolute(backend.window, x, y) for x, y in backend.clicks]
        self.assertEqual(abs_clicks, [(613, 17), (500, 143), self.CLAIM_ABS])  # 2 步导航 + 仅 1 次领取
        self.assertTrue(any(p.name.endswith("-recheck.png") for p in backend.captures))  # 点击前复核截图留证

    def test_card_open_on_pre_is_not_mistaken_for_claimed(self):
        # pre 图已是打开的未领卡片（黑色 Check in）：前置识别只拦截 claimed，不得把可领当成已领
        backend = SampleBackend(pre=self.UNCLAIMED, state=self.UNCLAIMED, after=self.CLAIMED)
        outcome = run_offline(self.adapter, backend, dry_run=False)
        self.assertIs(outcome.status, ClaimStatus.SUCCESS)
        self.assertNotIn("pre_recognized", outcome.detail)
        self.assertEqual(len(backend.clicks), 3)

    def test_dry_run_unclaimed_is_would_claim_without_claim_click(self):
        backend = self._solo_pre_backend(state=self.UNCLAIMED, after=self.CLAIMED)
        outcome = run_offline(self.adapter, backend, dry_run=True)
        self.assertIs(outcome.status, ClaimStatus.WOULD_CLAIM)
        self.assertEqual(outcome.detail["recognized"], STATE_CLAIMABLE)
        self.assertFalse(outcome.detail["clicked"])
        self.assertEqual(len(backend.clicks), 2)  # 仅导航
        self.assertNotIn(tuple(outcome.detail["button_center"]), backend.clicks)
        self.assertFalse(any(p.name.endswith("-recheck.png") for p in backend.captures))  # dry-run 不做点击前复核

    def test_ide_layout_stops_before_any_click(self):
        # 2026-12-26 06:54 现场：宽度 1812（宽度守卫放行）但为「IDE」布局 → 布局守卫在导航前停止
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                backend = SampleBackend(pre=self.IDE_PRE, state=self.IDE_STATE)
                outcome = run_offline(self.adapter, backend, dry_run=dry_run)
                self.assertIs(outcome.status, ClaimStatus.UNKNOWN)
                self.assertEqual(backend.clicks, [])
                self.assertEqual(outcome.detail["actions"], [])
                self.assertFalse(outcome.detail["clicked"])
                self.assertEqual(outcome.detail["method"], "layout_guard")
                self.assertIsNone(outcome.detail["recognized"])
                self.assertIn("SOLO", outcome.detail["layout_guard"]["expect"])
                self.assertIn("布局", outcome.message)
                self.assertEqual(len(outcome.detail["screenshots"]), 1)  # 仅 pre 图
                self.assertEqual(outcome.detail["attempts"], 1)

    def test_unknown_samples_never_click_claim(self):
        # 全部负样本（漏导航 / IDE 布局）走真实 claim 流程：一律 unknown，领取点击绝不发生
        negatives = ("trae-cn-20261224-missed-nav.png", "trae-cn-20261225-missed-nav-pre.png", "trae-cn-20261225-missed-nav.png", self.IDE_PRE, self.IDE_STATE)
        for sample in negatives:
            for dry_run in (False, True):
                with self.subTest(sample=sample, dry_run=dry_run):
                    backend = SampleBackend(pre=sample, state=sample)
                    outcome = run_offline(self.adapter, backend, dry_run=dry_run)
                    self.assertIs(outcome.status, ClaimStatus.UNKNOWN)
                    self.assertFalse(outcome.detail["clicked"])
                    self.assertNotEqual(outcome.detail.get("recognized"), STATE_CLAIMABLE)
                    self.assertEqual(backend.clicks, [])  # 宽度守卫 / 布局守卫都在导航前停止
                    self.assertNotIn("button_center", outcome.detail)  # 从未解析出领取点击目标

    def test_synthetic_unknowns_never_click_claim(self):
        # 合成负样本：黑色按钮但卡片未打开 / 灰色 Claimed 像素但卡片未打开 → unknown，不点击
        unclaimed = load_sample(self.UNCLAIMED)
        claimed = load_sample(self.CLAIMED)
        closed = load_sample(self.IDE_PRE)
        anchor = self.adapter.ui_profile["button"]["claimable_requirements"][0]["region"]
        button = self.adapter.ui_profile["button"]["region"]
        cases = {
            "black button, card closed": mask_region(unclaimed, anchor, closed),
            "claimed pixels, card closed": mask_region(closed, button, claimed),
        }
        for label, image in cases.items():
            for dry_run in (False, True):
                with self.subTest(case=label, dry_run=dry_run):
                    backend = self._solo_pre_backend(state=self.UNCLAIMED, images={"state": image, "recheck": image})
                    outcome = run_offline(self.adapter, backend, dry_run=dry_run)
                    self.assertIs(outcome.status, ClaimStatus.UNKNOWN)
                    self.assertFalse(outcome.detail["clicked"])
                    self.assertIsNone(outcome.detail["recognized"])
                    self.assertEqual(len(backend.clicks), 2)  # 仅导航，无领取点击

    def test_recheck_blocks_click_when_card_closes_before_click(self):
        # 识别为可领后、点击前卡片被关闭（复核图 = IDE 布局）：点击前复核发现状态变化 → unknown，未点击
        backend = self._solo_pre_backend(state=self.UNCLAIMED, recheck=self.IDE_STATE, after=self.CLAIMED)
        outcome = run_offline(self.adapter, backend, dry_run=False)
        self.assertIs(outcome.status, ClaimStatus.UNKNOWN)
        self.assertFalse(outcome.detail["clicked"])
        self.assertIsNone(outcome.detail["recheck_state"])
        self.assertEqual(outcome.detail["recognized"], STATE_CLAIMABLE)  # 首次识别结果保留
        self.assertIn("复核", outcome.message)
        self.assertEqual(len(backend.clicks), 2)  # 仅导航，无领取点击
        self.assertTrue(any(p.name.endswith("-recheck.png") for p in backend.captures))

    def test_recheck_showing_claimed_does_not_click_and_reports_claimed(self):
        backend = self._solo_pre_backend(state=self.UNCLAIMED, recheck=self.CLAIMED, after=self.CLAIMED)
        outcome = run_offline(self.adapter, backend, dry_run=False)
        self.assertIs(outcome.status, ClaimStatus.ALREADY_CLAIMED)
        self.assertFalse(outcome.detail["clicked"])
        self.assertEqual(outcome.detail["recheck_state"], STATE_CLAIMED)

    def test_window_geometry_change_blocks_clicks(self):
        # 激活后窗口在点击前被缩小：点击前核对几何发现变化 → error，连导航都不点
        backend = self._solo_pre_backend(state=self.UNCLAIMED, after=self.CLAIMED)
        backend.geometry_changes = 400
        outcome = run_offline(self.adapter, backend, dry_run=False)
        self.assertIs(outcome.status, ClaimStatus.ERROR)
        self.assertEqual(backend.clicks, [])
        self.assertFalse(outcome.detail["clicked"])
        self.assertEqual(outcome.detail["window_changed"]["after"], [0, 0, 1412, 727])

    def test_window_closed_before_click_blocks_clicks(self):
        backend = self._solo_pre_backend(state=self.UNCLAIMED, after=self.CLAIMED)
        backend.window_geometry = lambda window_id: None
        outcome = run_offline(self.adapter, backend, dry_run=False)
        self.assertIs(outcome.status, ClaimStatus.ERROR)
        self.assertEqual(backend.clicks, [])
        self.assertIsNone(outcome.detail["window_changed"]["after"])

    def test_trae_missed_nav_stops_unknown_without_claim_click(self):
        adapter = get_adapter("trae-cn")
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                backend = SampleBackend(
                    pre="trae-cn-20261225-missed-nav-pre.png",
                    state="trae-cn-20261225-missed-nav.png",
                )
                with tempfile.TemporaryDirectory() as tmp:
                    outcome = adapter.claim(dry_run=dry_run, screenshot_dir=tmp, backend=backend)
                self.assertIs(outcome.status, ClaimStatus.UNKNOWN)
                self.assertFalse(outcome.detail["clicked"])
                # 2026-12-25 现场为 1045 宽，低于导航校准宽度：守卫在导航前停止，不点击任何导航/领取
                self.assertEqual(backend.clicks, [])
                self.assertEqual(outcome.detail["actions"], [])
                guard = outcome.detail["navigation_guard"]
                self.assertEqual(guard["calibrated_width"], 1812)
                self.assertEqual(guard["actual_width"], 1045)


# 发布版样本的打码框 (x1, y1, x2, y2)：账号头像 / 账号名 / 积分余额 / 对话正文，已填充为周边底色。
# tests/samples 里的每张图都必须在表内（新增样本先目检打码再入库）；框内必须保持纯色，
# 且永不与任何识别用像素区域相交（SamplePrivacyRedactionTests）。
REDACTED_BOXES: dict[str, list[tuple[int, int, int, int]]] = {
    # WorkBuddy：左下角头像 + 客户端打码手机号（账号名）
    "workbuddy-20261224-unclaimed.png": [(12, 633, 142, 670)],
    "workbuddy-20261224-claimed.png": [(12, 633, 142, 670)],
    "workbuddy-20261225-unclaimed.png": [(12, 633, 142, 670)],
    "workbuddy-20261225-claimed-after.png": [(12, 633, 142, 670)],
    # Qoder：左栏字母头像
    "qoder-cn-20261224-unclaimed.png": [(12, 432, 37, 457)],
    "qoder-cn-20261224-claimed.png": [(12, 432, 37, 457)],
    # Trae「SOLO」布局：对话栏右上头像 + 对话正文
    "trae-cn-20261226-unclaimed.png": [(604, 8, 632, 34), (218, 38, 638, 544)],
    "trae-cn-20261226-claimed.png": [(604, 8, 632, 34), (218, 38, 638, 544)],
    "trae-cn-20261224-claimed.png": [(604, 8, 632, 34), (218, 38, 638, 594)],
    "trae-cn-20261225-missed-nav-pre.png": [(604, 8, 632, 34), (218, 38, 636, 542)],
    "trae-cn-20261224-missed-nav.png": [(512, 141, 538, 165), (128, 166, 560, 592)],
    "trae-cn-20261225-missed-nav.png": [(538, 134, 565, 162), (150, 166, 560, 592)],
    # Trae「IDE」布局：顶栏积分余额 + 头像，右侧对话正文
    "trae-cn-20261226-ide-layout-pre.png": [(1518, 8, 1610, 36), (1395, 86, 1790, 536)],
    "trae-cn-20261226-ide-layout.png": [(1518, 8, 1610, 36), (1395, 86, 1790, 536)],
}

# 例外：「IDE」布局负样本里 TRAE 对话面板正好处在签到卡片的位置，对话正文的打码框必然与
# 按钮盒 / 卡片锚点相交。打码只是把聊天文字换成面板自身的底色（更“干净”的未打开状态），
# 这两张图仍必须判 unknown / 触发布局守卫（ScreenshotRegressionTests、TraeFlowHardeningTests）。
REDACTION_OVERLAP_ALLOWED = {
    ("trae-cn-20261226-ide-layout-pre.png", (1395, 86, 1790, 536)),
    ("trae-cn-20261226-ide-layout.png", (1395, 86, 1790, 536)),
}


def _intersects(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _recognition_regions(tool_id: str, width: int, height: int) -> list[tuple[int, int, int, int]]:
    """适配器 profile 中所有参与像素识别的区域，按样本尺寸解析成像素盒。"""
    profile = get_adapter(tool_id).effective_profile()
    button = profile.get("button") or {}
    regions: list[Any] = []
    if button.get("region") is not None:
        regions.append(button["region"])
    for key in ("claimed_evidence", "claimed_requirements", "claimable_requirements"):
        for item in button.get(key) or []:
            if item.get("region") is not None:
                regions.append(item["region"])
    if (profile.get("layout_guard") or {}).get("region") is not None:
        regions.append(profile["layout_guard"]["region"])
    login = profile.get("login") or {}
    if login.get("pixel") and login.get("region") is not None:
        regions.append(login["region"])
    return [screen.resolve_box(region, width, height) for region in regions]


class SamplePrivacyRedactionTests(unittest.TestCase):
    """发布版样本不含账号信息：打码框保持纯色，且不触碰任何识别用像素区域。"""

    def test_every_sample_is_listed_and_redaction_boxes_are_solid(self):
        files = sorted(p.name for p in SAMPLES.glob("*.png"))
        self.assertEqual(files, sorted(REDACTED_BOXES), "新增样本必须先目检打码并登记打码框")
        for filename, boxes in REDACTED_BOXES.items():
            image = load_sample(filename)
            for box in boxes:
                with self.subTest(sample=filename, box=box):
                    x1, y1, x2, y2 = box
                    self.assertTrue(0 <= x1 < x2 <= image.width and 0 <= y1 < y2 <= image.height)
                    first = bytes(image.pixels[(y1 * image.width + x1) * 3 : (y1 * image.width + x1) * 3 + 3])
                    stride = image.width * 3
                    for y in range(y1, y2):
                        row = image.pixels[y * stride + x1 * 3 : y * stride + x2 * 3]
                        self.assertEqual(row, first * (x2 - x1), f"{filename} {box} 内出现非纯色像素（疑似未打码原图）")

    def test_redaction_never_touches_recognition_regions(self):
        for filename, boxes in REDACTED_BOXES.items():
            # 样本命名规则 <tool-id>-<日期>-...，tool-id 本身可能含连字符（qoder-cn / trae-cn）
            tool_id = next(a.id for a in all_adapters() if filename.startswith(a.id + "-"))
            image = load_sample(filename)
            for region in _recognition_regions(tool_id, image.width, image.height):
                for box in boxes:
                    if (filename, box) in REDACTION_OVERLAP_ALLOWED:
                        continue
                    with self.subTest(sample=filename, region=region, box=box):
                        self.assertFalse(_intersects(region, box))


class NavigationGuardTests(unittest.TestCase):
    def test_navigation_width_guard_and_scaled_positions_1812_vs_1045(self):
        profile = get_adapter("trae-cn").ui_profile
        # 1812 校准宽度：允许导航，坐标按相对比例换算回校准像素点
        self.assertIsNone(automation.navigation_width_guard(profile, 1812))
        win1812 = WindowInfo("1", "Trae", "trae cn", 0, 0, 1812, 727)
        self.assertEqual(screen.relative_to_absolute(win1812, 0.3383, 0.0234), (613, 17))
        self.assertEqual(screen.relative_to_absolute(win1812, 0.2759, 0.1967), (500, 143))
        # 1045 现场宽度：若按宽度线性缩放会得到错误点击点 (354,17)/(288,143)，
        # 实际布局非等比（头像不在该点、菜单坐标未校准）→ 守卫必须拦截
        guard = automation.navigation_width_guard(profile, 1045)
        self.assertIsNotNone(guard)
        self.assertEqual(guard["calibrated_width"], 1812)
        self.assertEqual(guard["actual_width"], 1045)
        self.assertAlmostEqual(guard["deviation"], round((1812 - 1045) / 1812, 4))
        win1045 = WindowInfo("2", "Trae", "trae cn", 0, 0, 1045, 727)
        self.assertEqual(screen.relative_to_absolute(win1045, 0.3383, 0.0234), (354, 17))
        self.assertEqual(screen.relative_to_absolute(win1045, 0.2759, 0.1967), (288, 143))
        # 未配置 navigation_guard 的 profile 不拦截（兼容其它端）
        self.assertIsNone(automation.navigation_width_guard({}, 1045))
        self.assertIsNone(automation.navigation_width_guard({"navigation_guard": {}}, 1045))

    def test_trae_1045_navigation_guard_stops_before_clicks(self):
        adapter = get_adapter("trae-cn")
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                backend = SampleBackend(
                    pre="trae-cn-20261225-missed-nav-pre.png",
                    state="trae-cn-20261225-missed-nav.png",
                )
                with tempfile.TemporaryDirectory() as tmp:
                    outcome = adapter.claim(dry_run=dry_run, screenshot_dir=tmp, backend=backend)
                self.assertIs(outcome.status, ClaimStatus.UNKNOWN)
                self.assertEqual(backend.clicks, [])  # 导航/领取均未点击
                self.assertFalse(outcome.detail["clicked"])
                self.assertEqual(outcome.detail["actions"], [])
                self.assertEqual(outcome.detail["method"], "navigation_guard")
                self.assertIsNone(outcome.detail["recognized"])
                self.assertEqual(outcome.detail["attempts"], 1)
                self.assertEqual(len(outcome.detail["screenshots"]), 1)  # 仅 pre 图
                self.assertEqual(outcome.detail["navigation_guard"]["actual_width"], 1045)


if __name__ == "__main__":
    unittest.main()
