"""WorkBuddy 适配器（含 UI 自动领取层）。

入口：左下角头像 → Buddy Station → 轮播第 1 张卡片的 Claim 100 credits daily；每日 100 积分。
官方未公布固定刷新时刻，refresh_time 留空，由 config.json 的 default_refresh_time（默认 00:00）决定日切时间。

实地校准记录（2026-12-23/24/25，DISPLAY=:1，窗口高 679）：
- 左下角头像 (46,647) → 菜单 Buddy Station (95,309) → 轮播第 1 个圆点 (32,605)；
- 按钮固定在左下卡片：锚定 bottom-left [160,-96,256,-64]（该高度下 x160..256,y583..615），
  不随窗口宽度缩放；
- 2026-12-24 未领日实测：未领“Claim Now”为黑底白字，lum=0.506/std=0.432/sat=0.000/
  dark=0.530/bright=0.416 → 判 claimable；已领“Claimed today”浅灰底灰字，
  lum=0.930/std=0.065/sat=0.000/dark=0.000/bright=0.923 → 判 claimed。
- 2026-12-25 根因：点击 Claim Now 实际领取成功，但卡片轮播自动切到下一张
  “Invite & earn up to 30k!”（黑底白字 Refer Now），原按钮区域统计变为
  lum=0.578/std=0.383/sat=0.000/dark=0.504/bright=0.439，仍满足旧 claimable 阈值，
  导致验证误判 claimable → verify_failed。领后现场图在左下卡片标题处出现绿色
  “Claimed”徽标（实测锚定区域 bottom-left [105,-168,175,-140]：green=0.470/
  color=0.496/sat=0.467/lum=0.735；其余未领/已领/Buddy Station 样本均 green=0.000）
  → 作为正向 claimed 证据；同时用卡片内绿色“100”文字（bottom-left [56,-146,98,-126]：
  green=0.148/color=0.174；Invite 卡片为 0.000/0.000）作为 claimable 的必要条件，
  不满足一律 unknown、绝不盲点。绿色“Claimed”徽标只在 2026-12-25 领后样本实测到一次，
  若后续客户端改版/文案变化导致不命中，则回落为 unknown，不会误点。
"""
from . import register
from ._ui import UiClaimAdapter


class WorkBuddyAdapter(UiClaimAdapter):
    id = "workbuddy"
    name = "WorkBuddy"
    order = 10
    auto_claim_verified = True  # 2026-12-26 自动 +100 并验证；2026-12-27 进入时已领，只验证了已领态识别
    auto_claim_note = "2026-12-26 自动 +100 并验证；2026-12-27 仅验证已领态识别（未点击）"
    daily_amount = 100
    refresh_time = None
    claim_steps = (
        "打开 WorkBuddy 客户端，确认已经登录",
        "点击左下角头像打开账号菜单",
        "点击 Buddy Station（若轮播切走，点第 1 个圆点回到每日领取卡片）",
        "点击 Claim 100 daily（界面文案 Claim 100 credits daily）领取每日 100 积分（已领时显示 Claimed today）",
        "领取成功后回到本看板点击“标记已领”（命令行 claim 会自动识别并记录）",
    )
    notes = "每日 100 积分；入口以客户端当前版本为准。自动领取需 X11（xdotool/scrot）。"
    launch_hints = {
        "darwin": 'launch_command 填 open，launch_args 填 ["-a", "<应用名>"]（可在“应用程序”里查看实际名称）',
        "win32": "launch_command 填客户端 .exe 的完整安装路径（可右键快捷方式 → 打开文件位置 查看）",
        "linux": "launch_command 填客户端可执行文件名或完整路径",
    }
    ui_profile = {
        "calibrated": True,
        "window_classes": ["workbuddy", "WorkBuddy"],
        "window_titles": ["WorkBuddy"],
        "launch_wait": 10.0,
        "after_activate_wait": 0.8,
        "verify_wait": 2.0,
        "ocr": {"langs": "eng"},
        "steps": [
            {"action": "key", "key": "Escape", "wait": 0.2, "desc": "收起可能已打开的浮层"},
            {"action": "click", "x": 0.0254, "y": 0.9529, "wait": 0.8, "desc": "点击左下角账号头像"},
            {"action": "click", "x": 0.0524, "y": 0.4551, "wait": 1.2, "desc": "点击菜单中的 Buddy Station"},
            {"action": "click", "x": 0.0177, "y": 0.8910, "wait": 0.5, "desc": "点击轮播第 1 个圆点，停在每日领取卡片"},
        ],
        "login": {
            # 登录失效时左侧栏会出现 Sign in / 登录；仅在 OCR 可用时启用
            "region": [0.0, 0.0, 0.17, 1.0],
            "text": ["sign in", "log in", "登录", "注册", "扫码登录"],
        },
        "button": {
            # 卡片固定贴左下（像素固定，不随窗口宽度缩放）：锚定左下角，679 高时即 x 160..256、y 583..615
            "region": {"anchor": "bottom-left", "box": [160, -96, 256, -64]},
            "text": {
                "claimed": ["claimed today", "claimed", "已领取", "已领", "已签到"],
                "claimable": ["claim 100", "claim", "领取"],
            },
            "pixel": {
                # 2026-12-24 实测：已领浅灰按钮 lum=0.930/std=0.065/sat=0.000/dark=0.000/bright=0.923
                "claimed": {
                    "max_saturation": 0.10,
                    "min_luminance": 0.85,
                    "max_luminance": 0.98,
                    "max_luminance_std": 0.12,
                    "min_luminance_std": 0.02,
                    "max_color_ratio": 0.05,
                    "max_dark_ratio": 0.01,
                },
                # 2026-12-24 实测未领“Claim Now”为黑底白字按钮：
                # lum=0.506/std=0.432/sat=0.000/dark=0.530/bright=0.416
                "claimable": {
                    "max_saturation": 0.10,
                    "min_luminance": 0.35,
                    "max_luminance": 0.62,
                    "min_luminance_std": 0.15,
                    "max_color_ratio": 0.05,
                    "min_dark_ratio": 0.35,
                },
            },
            # 2026-12-25 领后现场实测：卡片标题处绿色 Claimed 徽标，
            # region 实测 green=0.470/color=0.496/sat=0.467/lum=0.735；
            # 未领/已领 Buddy Station 及 Invite 负样本均 green=0.000/color=0.000/sat=0.000。
            # 阈值取实测与负样本之间的大间隔值（非编造），命中即正向判 claimed。
            "claimed_evidence": [
                {
                    "region": {"anchor": "bottom-left", "box": [105, -168, 175, -140]},
                    "pixel": {
                        "claimed": {
                            "min_green_ratio": 0.25,
                            "min_color_ratio": 0.25,
                            "min_saturation": 0.25,
                            "max_saturation": 0.80,
                            "min_luminance": 0.55,
                            "max_luminance": 0.90,
                        }
                    },
                }
            ],
            # 可领必要条件：卡片内绿色“100”文字（Claim 100 credits daily）。
            # 实测 green=0.148/color=0.174（Unclaimed/Claimed/今日未领样本一致），
            # Invite 领后卡片同区域 green=0.000/color=0.000；不满足则 unknown，避免盲点 Refer Now。
            "claimable_requirements": [
                {
                    "region": {"anchor": "bottom-left", "box": [56, -146, 98, -126]},
                    "pixel": {"claimable": {"min_green_ratio": 0.08, "min_color_ratio": 0.10}},
                }
            ],
        },
    }


register(WorkBuddyAdapter)
