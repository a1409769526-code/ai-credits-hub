"""Qoder 国内版（主客户端）适配器（含 UI 自动领取层）。

入口：左下角头像 → Rewards center → Claim 100 Credits Daily；每日 100 积分，每日 10:00 刷新。

实地校准记录（2026-12-23/24，DISPLAY=:1）：
- 2026-12-23：经云电脑浏览器已有登录态点 Sign in → 继续登录（无验证码），1045x727 校准入口；
- 2026-12-24：最大化 1812x727 复测，左栏头像 N (24,427) → 菜单 Rewards center (150,360)，
  弹窗 Exclusive activity benefits 加载等待 4s；按钮相对窗口中心固定：
  锚定 top-center [163,380,243,410]（1045 宽→x686..766，1812 宽→x1069..1149）；
- 像素实测：已领灰按钮 lum=0.690/std=0.184/sat=0.010/dark=0.000/bright=0.265 → claimed；
  未领黑底白字“Claim” lum=0.481/std=0.403/sat=0.045/dark=0.588/bright=0.367 → claimable。
"""
from . import register
from ._ui import UiClaimAdapter


class QoderCnAdapter(UiClaimAdapter):
    id = "qoder-cn"
    name = "Qoder 国内版"
    order = 20
    daily_amount = 100
    refresh_time = "10:00"
    auto_claim_verified = True  # 2026-12-25 / 12-26 / 12-27 真实未领日自动 +100，领后验证通过
    auto_claim_note = "2026-12-25、12-26、12-27 自动 +100 并验证"
    claim_steps = (
        "打开 Qoder 国内版主客户端，确认已经登录",
        "点击左下角头像",
        "进入 Rewards center（奖励中心）",
        "点击 Claim 100 Credits Daily 领取每日 100 积分（每日 10:00 刷新）",
        "领取成功后回到本看板点击“标记已领”（命令行 claim 会自动识别并记录）",
    )
    notes = "每日 100 Credits，每日 10:00 刷新；入口以客户端当前版本为准。自动领取需 X11（xdotool/scrot）。"
    launch_hints = {
        "darwin": 'launch_command 填 open，launch_args 填 ["-a", "<应用名>"]（可在“应用程序”里查看实际名称）',
        "win32": "launch_command 填客户端 .exe 的完整安装路径（可右键快捷方式 → 打开文件位置 查看）",
        "linux": "launch_command 填客户端可执行文件名或完整路径",
    }
    ui_profile = {
        # 2026-12-23/24 已在登录态下实地校准（见模块文档）：入口导航与按钮识别均可用
        "calibrated": True,
        "window_classes": ["qoder-cn", "Qoder CN"],
        "window_titles": ["Qoder CN"],
        "launch_wait": 10.0,
        "after_activate_wait": 0.8,
        "verify_wait": 2.0,
        "ocr": {"langs": "eng"},
        # 2026-12-24 在最大化 1812x727 布局复测：左栏头像 N 中心 (24, 427) → 菜单 Rewards center (150, 360)
        "steps": [
            {"action": "key", "key": "Escape", "wait": 0.2, "desc": "收起可能已打开的浮层"},
            {"action": "click", "x": 0.0132, "y": 0.5873, "wait": 1.2, "desc": "点击左下角头像"},
            {"action": "click", "x": 0.0828, "y": 0.4952, "wait": 4.0, "desc": "点击 Rewards center"},
        ],
        "login": {
            "region": [0.0522, 0.7422, 0.1899, 0.7982],
            "text": ["sign in", "sign up", "log in", "login", "登录", "注册", "扫码登录"],
            "pixel": {
                "min_saturation": 0.20,
                "max_luminance": 0.55,
                "min_color_ratio": 0.50,
            },
        },
        "button": {
            # 奖励弹窗水平居中，按钮固定在窗口中心右侧：top-center 锚点 + 像素偏移
            # 1045 宽 → x 686..766；1812 宽 → x 1069..1149；y 380..410
            "region": {"anchor": "top-center", "box": [163, 380, 243, 410]},
            "text": {
                "claimed": ["claimed", "already claimed", "已领取", "已领"],
                "claimable": ["claim 100", "claim", "领取"],
            },
            "pixel": {
                # 2026-12-24 实测已领灰按钮：lum=0.690/std=0.184/sat=0.010/dark=0.000/bright=0.265
                "claimed": {
                    "max_saturation": 0.10,
                    "min_luminance": 0.60,
                    "max_luminance": 0.78,
                    "min_luminance_std": 0.05,
                    "max_luminance_std": 0.30,
                    "max_color_ratio": 0.05,
                    "max_dark_ratio": 0.02,
                },
                # 2026-12-24 实测未领“Claim”为黑底白字按钮：
                # lum=0.481/std=0.403/sat=0.045/dark=0.588/bright=0.367
                "claimable": {
                    "max_saturation": 0.10,
                    "min_luminance": 0.35,
                    "max_luminance": 0.58,
                    "min_luminance_std": 0.20,
                    "max_luminance_std": 0.50,
                    "max_color_ratio": 0.05,
                    "min_dark_ratio": 0.35,
                },
            },
        },
    }


register(QoderCnAdapter)
