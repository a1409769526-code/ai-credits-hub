"""Trae 国内版适配器（含 UI 自动领取层）。

入口：右上角（对话栏右上）头像 → Daily Check-in；每日 50 积分。
官方未公布固定刷新时刻，refresh_time 留空，由 config.json 的 default_refresh_time（默认 00:00）决定日切时间。

实地校准记录（2026-12-23 ~ 2026-12-26，DISPLAY=:1，窗口最大化 1812x727，「SOLO」布局）：
- 2026-12-24 复测：头像 (613,17) → 菜单 Daily Check-in (500,143)；不使用 Escape
  （有运行中任务时 Escape 会触发“Stop the running task?”确认框）；
- 签到卡片贴右上：锚定 top-right [-126,304,-16,335]（1812 宽→x1686..1796；1045 宽→x919..1029）；
- 已领灰按钮像素：lum=0.833/std=0.058/sat=0.044/dark=0.000/bright=0.119 →
  四重证据判 claimed；未打开卡片/非按钮区域必须判 unknown，旧版右栏灰底误判 claimed 已修复；
- 2026-12-25 未领日现场图（1045x727）经核对均未打开 Daily Check-in 卡片，当时没有真实的“未领按钮”
  样本，因此未编造 claimable 阈值；这些现场图与 trae-cn-20261224-missed-nav.png 一起作为漏导航负样本。
- 2026-12-25 跟进修复：1045x727 未最大化时布局并非 1812 的等比缩放（头像约在 (535,143)，菜单位置
  未校准），线性缩放会点偏。增加 ``navigation_guard``：宽度偏离 1812 超过容差时在**执行任何导航
  点击前**返回 unknown、不点击导航/领取。

2026-12-26 真实样本校准（tests/samples/trae-cn-20261226-*.png，均为手动在最大化 1812x727「SOLO」
布局下留存的原有截图副本，离线像素统计，未新增任何 GUI 操作）：
- 未领按钮 ``trae-cn-20261226-unclaimed.png``：黑底白字 “Check in”，按钮区实测
  lum=0.335/std=0.251/sat=0.098/color=0.000/dark=0.823/bright=0.136 → claimable。
  旧的“高饱和彩色”占位规则（无样本支撑）已删除，改为该真实黑按钮的窄带阈值。
- 已领按钮 ``trae-cn-20261226-claimed.png``：灰色 “Claimed”，lum=0.833/std=0.058/sat=0.044/
  dark=0.000/bright=0.119，与 2026-12-24 样本逐项一致 → claimed。
- 卡片打开锚点（卡片头图，top-right [-238,54,-18,148]）：卡片打开时（未领 1 张 + 已领 10 张，
  共 11 张不同现场图）lum=0.086/std=0.153/sat=0.729/color=0.790/green=0.054/dark=0.935/bright=0.003
  完全一致；卡片未打开的全部负样本 dark≤0.046、color≤0.001。据此新增必要条件
  ``claimed_requirements`` / ``claimable_requirements``：按钮区像素规则只有在卡片确实打开时才生效，
  彻底杜绝“右栏/编辑器灰底被当成已领”与“任意黑色区域被当成可领”。
- 布局守卫 ``layout_guard``：2026-12-26 06:54 dry-run 现场图（trae-cn-20261226-ide-layout*.png，
  1812x727 但客户端为「IDE」布局）中导航点落在标题栏/编辑器，签到卡片未打开。左上角 SOLO/IDE
  切换控件（top-left [10,9,50,31]）在 SOLO 布局下为绿色胶囊（green=0.211/color=0.216/sat=0.245，
  16 张不同的 SOLO 布局样本一致），IDE 布局下 green=0.000/color=0.000/sat=0.017。宽度守卫通过后再校验该
  标识区域，不是 SOLO 布局即在**执行任何导航点击前**返回 unknown。
- 已领前置识别 ``pre_recognize_claimed``：激活后的第一张截图若已显示 Claimed（且卡片打开锚点
  命中），直接返回 already_claimed，连导航点击都不做。
- 不变式：任何无法同时满足“按钮规则 + 卡片打开锚点”的截图一律 unknown，绝不点击领取。
"""
from . import register
from ._ui import UiClaimAdapter

# 签到卡片头图（深色底 + 绿色礼盒图形）：卡片确实打开的正向锚点。未领与已领样本逐像素一致。
CARD_OPEN_REGION = {"anchor": "top-right", "box": [-238, 54, -18, 148]}
# 实测 dark=0.935/color=0.790/bright=0.003；卡片未打开的负样本 dark≤0.046/color≤0.001/bright≥0.926
CARD_OPEN_SPEC = {"min_dark_ratio": 0.80, "min_color_ratio": 0.60, "max_bright_ratio": 0.05}
CARD_OPEN_RULE = {"region": CARD_OPEN_REGION, "pixel": {"claimed": dict(CARD_OPEN_SPEC), "claimable": dict(CARD_OPEN_SPEC)}}

# 左上角 SOLO/IDE 布局切换控件中的 SOLO 段：SOLO 布局下为绿色胶囊（导航校准布局）。
# 实测 SOLO：lum=0.794/sat=0.245/color=0.216/green=0.211；IDE 布局：sat=0.017/color=0.000/green=0.000。
SOLO_LAYOUT_REGION = {"anchor": "top-left", "box": [10, 9, 50, 31]}
SOLO_LAYOUT_SPEC = {"min_luminance": 0.70, "max_luminance": 0.88, "min_saturation": 0.15, "min_color_ratio": 0.12, "min_green_ratio": 0.12}


class TraeCnAdapter(UiClaimAdapter):
    id = "trae-cn"
    name = "Trae 国内版"
    auto_claim_verified = True  # 2026-12-27 首个未领日全自动 +50 并验证（最大化 +「SOLO」布局）
    auto_claim_note = "2026-12-27 自动 +50 并验证；此前受宽度 / 布局守卫保护未点击"
    order = 30
    daily_amount = 50
    refresh_time = None
    claim_steps = (
        "打开 Trae 国内版客户端，确认已经登录",
        "点击对话栏右上角头像",
        "在弹出菜单中点击 Daily Check-in（每日签到）",
        "在 Daily check-in 卡片点击 Check in / 已领时显示 Claimed",
        "签到成功后回到本看板点击“标记已领”（命令行 claim 会自动识别并记录）",
    )
    notes = "每日 50 积分；入口以客户端当前版本为准。自动领取需 X11（xdotool/scrot），且客户端需处于「SOLO」布局并最大化到 1812 宽。"
    launch_hints = {
        "darwin": 'launch_command 填 open，launch_args 填 ["-a", "<应用名>"]（可在“应用程序”里查看实际名称）',
        "win32": "launch_command 填客户端 .exe 的完整安装路径（可右键快捷方式 → 打开文件位置 查看）",
        "linux": "launch_command 填客户端可执行文件名或完整路径",
    }
    ui_profile = {
        "calibrated": True,
        "window_classes": ["trae cn", "Trae CN"],
        "window_titles": ["TRAE CN", "Trae CN"],
        "launch_wait": 10.0,
        "after_activate_wait": 0.8,
        "verify_wait": 2.0,
        "ocr": {"langs": "eng"},
        # 导航宽度守卫：只信任 1812 校准布局（±2% 仅容忍窗口边框/取整差异）。
        # 1045 宽现场图实测布局非等比缩放（头像位置与菜单坐标均不同且菜单未校准），
        # 线性相对缩放会点偏；宽度明显偏离时 automation 直接返回 unknown 且不执行导航点击。
        "navigation_guard": {"calibrated_width": 1812, "max_width_deviation": 0.02},
        # 布局守卫：宽度达标后还必须是「SOLO」布局（2026-12-26 下午 IDE 布局点偏的根因）。
        "layout_guard": {"region": SOLO_LAYOUT_REGION, "pixel": dict(SOLO_LAYOUT_SPEC), "expect": "「SOLO」布局（左上角 SOLO/IDE 切换控件处于 SOLO）"},
        # 激活后的首张截图已显示 Claimed（且卡片打开锚点命中）时直接 already_claimed，不导航、不点击。
        "pre_recognize_claimed": True,
        # 2026-12-24 复测：头像 (613,17) → 菜单 Daily Check-in (500,143)，1812x727 最大化布局。
        # 不加 Escape 步骤：客户端有运行中任务时 Escape 可能触发“Stop the running task?”确认框。
        "steps": [
            {"action": "click", "x": 0.3383, "y": 0.0234, "wait": 0.8, "desc": "点击对话栏右上角账号头像"},
            {"action": "click", "x": 0.2759, "y": 0.1967, "wait": 1.5, "desc": "点击菜单中的 Daily Check-in"},
        ],
        "login": {
            # 登录失效时左侧栏会出现 Sign in / 登录；仅在 OCR 可用时启用
            "region": [0.0, 0.0, 0.07, 1.0],
            "text": ["sign in", "log in", "登录", "注册", "扫码登录"],
        },
        "button": {
            # 签到卡片固定贴右上：1812 宽 → x 1686..1796；1045 宽 → x 919..1029；y 304..335
            "region": {"anchor": "top-right", "box": [-126, 304, -16, 335]},
            "text": {
                "claimed": ["claimed", "already claimed", "已领取", "已领", "已签到"],
                "claimable": ["check in", "check-in", "claim", "领取", "签到"],
            },
            "pixel": {
                # 2026-12-24 与 2026-12-26 实测已领灰按钮（双重证据：亮度带 + 内部对比度/色偏/无暗字）：
                # lum=0.833/std=0.058/sat=0.044/dark=0.000/bright=0.119
                "claimed": {
                    "min_saturation": 0.02,
                    "max_saturation": 0.10,
                    "min_luminance": 0.78,
                    "max_luminance": 0.88,
                    "min_luminance_std": 0.02,
                    "max_luminance_std": 0.12,
                    "max_color_ratio": 0.05,
                    "max_dark_ratio": 0.01,
                },
                # 2026-12-26 真实未领样本：黑底白字 “Check in”
                # lum=0.335/std=0.251/sat=0.098/color=0.000/dark=0.823/bright=0.136。
                # 单样本校准：阈值取以实测值为中心的窄带，远离全部负样本
                # （已领灰 lum=0.833；卡片未打开/IDE 布局 lum≥0.928 且 dark≤0.057）。
                # 另需卡片打开锚点（claimable_requirements）同时命中才会判 claimable。
                "claimable": {
                    "min_luminance": 0.24,
                    "max_luminance": 0.44,
                    "min_luminance_std": 0.16,
                    "max_luminance_std": 0.34,
                    "max_saturation": 0.16,
                    "max_color_ratio": 0.05,
                    "min_dark_ratio": 0.65,
                    "min_bright_ratio": 0.08,
                    "max_bright_ratio": 0.25,
                },
            },
            # 按钮规则（claimed / claimable）生效的必要条件：Daily check-in 卡片确实打开着。
            "claimed_requirements": [CARD_OPEN_RULE],
            "claimable_requirements": [CARD_OPEN_RULE],
        },
    }


register(TraeCnAdapter)
