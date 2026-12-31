"""ZCode 适配器（Weekend Build / 限时体验套餐，已注册 id=zcode，默认启用）。

活动信息（2026-12-25/26 实测与客户端自带资料核对）：
- Weekend Build 两批：周五 21:00、周六 00:00（Asia/Shanghai），每批 100,000,000（1 亿）GLM-5.4 tokens，限量；
- 2026-12-25 第一批已手动领取：客户端本地日志在 21:04:35（Asia/Shanghai）记录
  ``coding-plan-subscription.claimManualPlan OK``，随后的 billing/balance 记录出现计划 ``ZCODE WEEKEND BUILD``
  （status=active，entitlement ``grant_units=100000000``、``period=one_time``、``starts_at=1798203875``）；
  ``ends_at/expires_at=1798419600`` = 2026-12-28 01:00 UTC（本机时区）= 2026-12-28 09:00 Asia/Shanghai。
  旧文档把“2026/12/28 01:00”标注为 Asia/Shanghai 是不准确的，这里按日志证据更正（01:00 UTC = 周一 09:00 上海）；
- 每个批次是独立的一次性计划（plan_id 形如 ``zcode-v3-start-plan-1225-…``，按日期区分），已领第一批不代表第二批已领。

活动卡片入口（“weekend card”，来自已安装客户端的界面字符串表 ``manualClaimPlan.*``，只读核对，未新增 GUI 操作）：
- 左下角横幅（重启 ZCode 后出现）：aria「可领取的体验套餐 / Claimable trial plan」、标签「限时可领取 /
  Limited-time offer」、副标题「{model} 一次性额度 / {model} one-time bonus」、按钮「领取 / Claim」、
  「关闭活动 / Close offer」；
- 点击「领取」先弹出确认票券（「开始时间 / Starts」「有效期至 / Valid until」），再点「开始体验 / Start using」
  才真正调用领取接口——即真实领取需要**两步点击**；
- 结果文案：「{plan} 领取成功 / You now have access to {plan}」「该套餐已经领取过 / You have already claimed this plan」
  「今日领取名额已用完 / Today's claim quota has been exhausted」「活动已结束或套餐暂不可领取」
  「验证码校验失败，请重试 / Captcha verification failed」「请先登录后再领取 / Sign in before claiming this plan」。

校准结论（2026-12-26，全部基于磁盘上已有资料，未启动/未点击 ZCode 界面）：
- 窗口身份：``WM_CLASS="zcode","zcode"``、标题 ``ZCode``（X 只读查询）；``ui_profile.window_classes=["zcode"]``；
- 已领识别（权威信号）：ZCode 桌面端自己的纯文本日志 ``~/.zcode/v2/logs/YYYY-MM-DD.log`` 中的
  ``billing/balance 请求完成`` 记录。只读取该类日志行，只提取计划名称/状态/时间戳/额度；**绝不读取**
  ``credentials.json``、``credential-secret``、sqlite 数据库或任何 cookie/token 文件，也不调用客户端的领取接口；
- 界面文案：上述字符串表作为 OCR 关键词（claimed / sold_out / unavailable / claimable / 登录 / 验证码）；
- **未校准、因此不编造**：活动卡片与确认弹窗的像素位置没有真实截图样本，``button.region`` 保持 None、
  ``pixel`` 为空；``allow_claim_click=false`` 且界面巡检始终以只识别模式运行——任何情况下都不点击领取。
  需要真实样本时运行 ``python3 -m app claim zcode --dry-run``，会把 ZCode 窗口的 pre/state 截图留存在
  data/screenshots/ 供后续校准两个按钮盒。

防重复领取（anti-duplicate）层层兜底：
1. Hub：当前批次已有领取记录 → 直接 already_claimed，不启动/不操作 GUI；真实点击台账对本适配器同样生效；
2. 时段守卫：不在可领取时段 → ``not_open``，不启动 GUI、不记录、不算错误；
3. 日志证据：客户端日志显示当前批次已有 Weekend Build 计划 → already_claimed，不操作 GUI；
4. 界面巡检永不点击；识别到已领 / 名额用完 / 活动结束 / 登录 / 验证码一律停下，单次不重试。

时间窗函数按 Asia/Shanghai 计算最近/下一批次（仅时间判断，不代表一定可领或有库存）。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from zoneinfo import ZoneInfo

from .. import automation
from ..core import local_zone
from . import register
from . import _ui
from ._ui import UiClaimAdapter
from .base import ClaimOutcome, ClaimStatus

ZCODE_TZ = ZoneInfo("Asia/Shanghai")
WEEKEND_BUILD_TOKEN_AMOUNT = 100_000_000
# 第一批实测 ends_at=1798419600：2026-12-28 01:00 UTC（本机时区）= 09:00 Asia/Shanghai
WEEKEND_BUILD_VALIDITY_EXAMPLE = "2026-12-28 01:00"
# 周五=4、周六=5（Python weekday 周一=0）；Asia/Shanghai 本地时间
WEEKEND_BUILD_SLOTS = (
    (4, 21, 0, "friday_21", "周五 21:00 批次"),
    (5, 0, 0, "saturday_00", "周六 00:00 批次"),
)
# 批次可领取时段的截止：该周末之后的周一 09:00（Asia/Shanghai）。依据 = 第一批计划的 ends_at
# （1798419600 = 2026-12-28 01:00 UTC = 周一 09:00 Asia/Shanghai，即这批 tokens 的有效期终点）；
# 领取入口的实际关闭时刻与第二批的截止时刻均未实测，保守地按同一时刻推定。
ACTIVITY_END_WEEKDAY = 0  # 周一
ACTIVITY_END_HOUR = 9

# ---- 客户端日志证据（已领状态的权威信号） -------------------------------------
EVIDENCE_MARKER = "billing/balance 请求完成"
PLAN_NAME_KEYWORD = "weekend build"
LOG_FILE_RE = re.compile(r"^\d{4}-\d\d-\d\d\.log$")
_PLAN_ID_RE = re.compile(r"start-plan-(\d{2})(\d{2})-", re.IGNORECASE)


def default_log_dir() -> Path:
    """ZCode 桌面端日志目录（可在 config 的 tools.zcode.ui_profile.evidence.log_dir 覆盖）。"""
    return Path.home() / ".zcode" / "v2" / "logs"


# ---- 界面文案（已安装客户端字符串表 manualClaimPlan.*；OCR 关键词来源） ------------
CARD_TEXTS: dict[str, Any] = {
    "banner": {
        "aria": ("可领取的体验套餐", "Claimable trial plan"),
        "tag": ("限时可领取", "Limited-time offer"),
        "subtitle": ("{model} 一次性额度", "{model} one-time bonus"),
        "claim": ("领取", "Claim"),
        "close": ("关闭活动", "Close offer"),
    },
    "confirm": ("开始体验", "Start using"),
    "success": ("{plan} 领取成功", "You now have access to {plan}"),
    "already_claimed": ("该套餐已经领取过。", "You have already claimed this plan."),
    "sold_out": ("今日领取名额已用完。", "Today's claim quota has been exhausted."),
    "unavailable": ("活动已结束或套餐暂不可领取。", "This offer has ended or is unavailable."),
    "captcha": ("验证码校验失败，请重试。", "Captcha verification failed. Please try again."),
    "login_required": ("请先登录后再领取。", "Sign in before claiming this plan."),
}

# 纯函数状态机动作
ACTION_CLICK_ONCE = "click_once"
ACTION_WOULD_CLAIM = "would_claim"
ACTION_STOP_NO_RETRY = "stop_no_retry"
ACTION_STOP_UNKNOWN = "stop_unknown"
ACTION_STOP_ALREADY_CLAIMED = "stop_already_claimed"
ACTION_STOP_NEED_LOGIN = "stop_need_login"
ACTION_STOP_NEED_CAPTCHA = "stop_need_captcha"
ACTION_STOP_NOT_OPEN = "stop_not_open"
ACTION_STOP_CLICK_UNCALIBRATED = "stop_click_uncalibrated"


@dataclass(frozen=True)
class BatchSlot:
    at: datetime
    batch_id: str
    label: str


def to_shanghai(now: datetime | None = None) -> datetime:
    """把时间转换为 Asia/Shanghai；无时区的 datetime 按 Asia/Shanghai 解释。"""
    if now is None:
        return datetime.now(ZCODE_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=ZCODE_TZ)
    return now.astimezone(ZCODE_TZ)


def _slot_candidates(now: datetime) -> list[BatchSlot]:
    """覆盖上周/本周/下周的候选批次，避免跨周边界漏算。"""
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    slots: list[BatchSlot] = []
    for week in (-1, 0, 1):
        base = monday + timedelta(days=7 * week)
        for weekday, hour, minute, batch_id, label in WEEKEND_BUILD_SLOTS:
            at = base + timedelta(days=weekday, hours=hour, minutes=minute)
            slots.append(BatchSlot(at=at, batch_id=batch_id, label=label))
    return slots


def next_batch(now: datetime | None = None) -> BatchSlot:
    """严格晚于 now 的下一个 Weekend Build 批次（Asia/Shanghai）。"""
    moment = to_shanghai(now)
    candidates = [slot for slot in _slot_candidates(moment) if slot.at > moment]
    return min(candidates, key=lambda slot: slot.at)


def latest_batch(now: datetime | None = None) -> BatchSlot:
    """不晚于 now 的最近一个 Weekend Build 批次（Asia/Shanghai）。"""
    moment = to_shanghai(now)
    candidates = [slot for slot in _slot_candidates(moment) if slot.at <= moment]
    return max(candidates, key=lambda slot: slot.at)


def activity_end(batch: BatchSlot) -> datetime:
    """批次可领取时段的截止：该周末之后的周一 09:00（Asia/Shanghai）。"""
    days_ahead = (ACTIVITY_END_WEEKDAY - batch.at.weekday()) % 7
    end = batch.at + timedelta(days=days_ahead)
    return end.replace(hour=ACTIVITY_END_HOUR, minute=0, second=0, microsecond=0)


def is_window_open(now: datetime | None = None) -> bool:
    """当前是否处于某个批次的可领取时段内（仅时间判断，不代表有库存）。"""
    moment = to_shanghai(now)
    batch = latest_batch(moment)
    return batch.at <= moment < activity_end(batch)


window_open = is_window_open  # 模块级别名（适配器实例另有同名方法）


def evaluate_time_window(now: datetime | None = None) -> dict[str, Any]:
    """按 Asia/Shanghai 判断当前批次时间窗（只做时间计算，不代表可领或有库存）。"""
    moment = to_shanghai(now)
    previous = latest_batch(moment)
    upcoming = next_batch(moment)
    return {
        "timezone": "Asia/Shanghai",
        "now": moment.isoformat(),
        "latest_batch": previous.label,
        "latest_batch_at": previous.at.isoformat(),
        "latest_batch_id": previous.batch_id,
        "next_batch": upcoming.label,
        "next_batch_at": upcoming.at.isoformat(),
        "seconds_since_latest_batch": int((moment - previous.at).total_seconds()),
        "seconds_until_next_batch": int((upcoming.at - moment).total_seconds()),
        "window_open": is_window_open(moment),
        "activity_ends_at": activity_end(previous).isoformat(),
    }


# ---- 客户端日志证据 ------------------------------------------------------------
def parse_balance_record(line: str) -> dict[str, Any] | None:
    """解析 ZCode 桌面端日志中的 ``billing/balance 请求完成`` 记录行。

    只认这一类行（行内标志 + 其后的 JSON 对象）；其它任何行（含凭据、请求头等内容）一律返回 None，
    调用方不会看到它们。解析失败同样返回 None。
    """
    index = line.find(EVIDENCE_MARKER)
    if index < 0:
        return None
    start = line.find("{", index)
    if start < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(line[start:].lstrip())
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _plans_of(record: dict[str, Any] | None) -> list[dict[str, Any]]:
    data = ((record or {}).get("payload") or {}).get("data")
    plans = data.get("plans") if isinstance(data, dict) else None
    return [plan for plan in plans if isinstance(plan, dict)] if isinstance(plans, list) else []


def _epoch(value: Any) -> datetime | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number <= 0:
        return None
    return datetime.fromtimestamp(number, ZCODE_TZ)


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment is not None else None


def _slot_at(at: datetime) -> BatchSlot | None:
    return next((slot for slot in _slot_candidates(at) if slot.at == at), None)


def batch_from_plan_id(plan_id: Any, reference: datetime) -> BatchSlot | None:
    """按 plan_id 的日期段（``start-plan-MMDD-``）推断所属批次：周五日期 → 周五 21:00 批，周六日期 → 周六 00:00 批。

    依据：第一批实测 plan_id ``zcode-v3-start-plan-1225-9c9789ed``（12-25 为周五）。
    年份取离 reference 最近的那一年；其它星期日期无法归入已知批次，返回 None。
    """
    match = _PLAN_ID_RE.search(str(plan_id or ""))
    if not match:
        return None
    month, day = int(match.group(1)), int(match.group(2))
    reference = to_shanghai(reference)
    dates = []
    for year in (reference.year - 1, reference.year, reference.year + 1):
        try:
            dates.append(datetime(year, month, day, tzinfo=ZCODE_TZ))
        except ValueError:
            continue
    if not dates:
        return None
    date = min(dates, key=lambda d: abs((d - reference).total_seconds()))
    if date.weekday() == 4:
        date = date.replace(hour=21)
    elif date.weekday() != 5:
        return None
    return _slot_at(date)


def plan_batches(plan: dict[str, Any], reference: datetime) -> list[BatchSlot]:
    """一个 Weekend Build 计划可能归属的批次（防重复领取取并集）：plan_id 日期段 + ``starts_at`` 两个信号。"""
    reference = to_shanghai(reference)
    batches: list[BatchSlot] = []
    for slot in (batch_from_plan_id(plan.get("plan_id"), reference), _slot_for_start(plan.get("starts_at"), reference)):
        if slot is not None and all(existing.at != slot.at for existing in batches):
            batches.append(slot)
    return batches


def _slot_for_start(value: Any, reference: datetime) -> BatchSlot | None:
    started = _epoch(value)
    return latest_batch(started) if started is not None else None


def weekend_build_plans(record: dict[str, Any] | None, reference: datetime) -> list[dict[str, Any]]:
    """从一条 billing/balance 记录里提取 Weekend Build 计划（名称含 “weekend build”），只保留非敏感字段。"""
    reference = to_shanghai(reference)
    plans = []
    for plan in _plans_of(record):
        if PLAN_NAME_KEYWORD not in str(plan.get("name") or "").lower():
            continue
        entitlements = [e for e in (plan.get("entitlements") or []) if isinstance(e, dict)]
        plans.append(
            {
                "name": plan.get("name"),
                "plan_id": plan.get("plan_id"),
                "status": plan.get("status"),
                "starts_at": _iso(_epoch(plan.get("starts_at"))),
                "ends_at": _iso(_epoch(plan.get("ends_at"))),
                "grant_units": [e.get("grant_units") for e in entitlements],
                "models": [e.get("show_name") for e in entitlements],
                "batches": [
                    {"id": slot.batch_id, "label": slot.label, "at": slot.at.isoformat()}
                    for slot in plan_batches(plan, reference)
                ],
            }
        )
    return plans


def claimed_in_batch(plan: dict[str, Any] | None, batch: BatchSlot) -> bool:
    """该计划是否覆盖指定批次（任一归属信号命中即算，宁可多判已领也不重复领取）。"""
    if not plan:
        return False
    return any(slot.at == batch.at for slot in plan_batches(plan, batch.at))


def read_plan_evidence(log_dir: Any, now: datetime | None = None, lookback_days: int = 10) -> dict[str, Any]:
    """读取客户端日志里最新一条 billing/balance 记录，判断当前批次是否已领（只读、绝不写、绝不读非日志文件）。

    - 只看文件名形如 ``YYYY-MM-DD.log`` 且在最近 ``lookback_days`` 天内的日志；目录不存在/不可读 → ``available=False``；
    - 以最新一条记录为准（计划列表是累积的，过期计划会从后续记录中消失）；
    - 返回值只含计划名称/状态/时间戳/额度等非敏感字段。
    """
    moment = to_shanghai(now)
    current = latest_batch(moment)
    directory = Path(log_dir) if log_dir else default_log_dir()
    latest: dict[str, Any] | None = None
    latest_at: str | None = None
    scanned = 0
    today = moment.date()
    if directory.is_dir():
        for path in sorted(directory.iterdir()):
            if not LOG_FILE_RE.match(path.name):
                continue
            try:
                file_date = datetime.strptime(path.stem, "%Y-%m-%d").date()
            except ValueError:
                continue
            age = (today - file_date).days
            if age < 0 or age > max(1, int(lookback_days)):
                continue
            scanned += 1
            try:
                with path.open("r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        record = parse_balance_record(line)
                        if record is not None:
                            latest, latest_at = record, (line[1:24] if line.startswith("[") else None)
            except OSError:
                continue
    raw_plans = [plan for plan in _plans_of(latest) if PLAN_NAME_KEYWORD in str(plan.get("name") or "").lower()]
    return {
        "available": latest is not None,
        "log_dir": str(directory),
        "record_at": latest_at,  # 日志行自带的时间戳（机器本地时区）
        "files_scanned": scanned,
        "plans": weekend_build_plans(latest, moment),
        "current_batch": {"id": current.batch_id, "label": current.label, "at": current.at.isoformat()},
        "current_batch_claimed": any(claimed_in_batch(plan, current) for plan in raw_plans),
    }


# ---- 纯函数：状态机 --------------------------------------------------------------
def claim_state_from_text(ocr_text: str | None) -> str | None:
    """OCR 文本中的登录/验证码优先停下；其余状态交给 ``classify_claim_state``。"""
    if not ocr_text:
        return None
    lowered = ocr_text.lower()
    if any(k.lower() in lowered for k in (automation.DEFAULT_TEXT_PATTERNS["need_captcha"] + CARD_TEXTS["captcha"])):
        return automation.STATE_NEED_CAPTCHA
    if any(k.lower() in lowered for k in CARD_TEXTS["login_required"]):
        return automation.STATE_NEED_LOGIN
    return None


def classify_claim_state(
    *,
    ocr_text: str | None = None,
    pixel_stats: dict[str, float] | None = None,
    profile: dict[str, Any] | None = None,
) -> str:
    """纯函数：识别 ZCode Weekend Build 领取状态。

    - 登录/验证码文案：任何情况下都返回 need_login / need_captcha（停下）；
    - 按钮盒未校准（``button.region`` 为 None）时：即使文本出现 Claim/Claimed 也一律 unknown（不编造阈值/坐标）；
      此时唯一的权威信号是 ``read_plan_evidence`` 的客户端日志证据；
    - 校准了 ``button.region`` 之后才按 profile 的 OCR 关键词分类（claimed / sold_out / unavailable / claimable）；
      像素阈值仍为空（没有真实截图样本），不做像素推断。
    """
    profile = profile if isinstance(profile, dict) else ZcodeAdapter.ui_profile
    gate = claim_state_from_text(ocr_text)
    if gate is not None:
        return gate
    button = profile.get("button") or {}
    if button.get("region") is None:
        return automation.STATE_UNKNOWN
    if ocr_text:
        state = automation.classify_text(ocr_text, button.get("text"))
        if state in automation.NO_CLICK_STATES + (automation.STATE_CLAIMABLE,):
            return state
    return automation.STATE_UNKNOWN


def resolve_claim_button_center(profile: dict[str, Any] | None, width: int, height: int) -> tuple[float, float] | None:
    """纯函数：解析活动卡片按钮中心（返回相对窗口比例）；未配置 region 返回 None。"""
    profile = profile if isinstance(profile, dict) else ZcodeAdapter.ui_profile
    region = (profile.get("button") or {}).get("region")
    if region is None or width <= 0 or height <= 0:
        return None
    from .. import screen  # 延迟导入：仅校准了按钮盒后才需要坐标换算

    box = screen.resolve_box(region, width, height)
    return ((box[0] + box[2]) / 2.0) / width, ((box[1] + box[3]) / 2.0) / height


def plan_action(
    state: str,
    *,
    dry_run: bool = False,
    already_clicked: bool = False,
    window_is_open: bool = True,
    claimed_evidence: bool = False,
    click_calibrated: bool = False,
) -> str:
    """纯函数状态机：已点过绝不重试；登录/验证码/未开放/已领证据/名额用完/活动结束一律停下；
    仅「可领 + 时段开放 + 无已领证据 + 点击路径已校准」才允许单次点击（或 dry-run 的 would_claim）。"""
    if already_clicked:
        return ACTION_STOP_NO_RETRY
    if state == automation.STATE_NEED_CAPTCHA:
        return ACTION_STOP_NEED_CAPTCHA
    if state == automation.STATE_NEED_LOGIN:
        return ACTION_STOP_NEED_LOGIN
    if not window_is_open:
        return ACTION_STOP_NOT_OPEN
    if claimed_evidence or state == automation.STATE_CLAIMED:
        return ACTION_STOP_ALREADY_CLAIMED
    if state == automation.STATE_CLAIMABLE:
        if not click_calibrated:
            return ACTION_STOP_CLICK_UNCALIBRATED
        return ACTION_WOULD_CLAIM if dry_run else ACTION_CLICK_ONCE
    return ACTION_STOP_UNKNOWN


class ZcodeAdapter(UiClaimAdapter):
    id = "zcode"
    name = "ZCode"
    auto_claim_level = "unsupported"  # 设计上不点击：allow_claim_click=false，界面巡检只截图识别
    auto_claim_short = "只识别不点击"
    balance_unit = "tokens"  # Weekend Build 的额度单位是 tokens；余额仍需手动录入
    auto_claim_note = "界面巡检只识别、任何情况不点击；已领批次依据客户端日志识别，需手动领取"
    order = 40
    # 注意：单位是 Weekend Build 每批 GLM-5.4 tokens（1 亿），不是每日积分；仅作元数据展示。
    daily_amount = WEEKEND_BUILD_TOKEN_AMOUNT
    amount_label = "每批 1 亿 GLM-5.4 tokens（Weekend Build，周五 21:00 / 周六 00:00 两批，限量）"
    amount_short = "1 亿 tokens/批"
    refresh_label = "周五21:00/周六00:00"
    refresh_time = None
    remind_at_period_start = True
    claim_reminder_text = (
        "ZCode Weekend Build 新批次已开始（周五 21:00 / 周六 00:00，每批 1 亿 GLM-5.4 tokens，限量）——"
        "自动领取不会点击，请在 ZCode 左下角活动卡片手动领取。"
    )
    claim_steps = (
        "重启 ZCode 客户端（活动卡片在启动后出现在左下角）",
        "查看左下角活动卡片：Weekend Build「限时可领取 / Limited-time offer」，GLM-5.4 一次性额度；周五 21:00、周六 00:00 两批（Asia/Shanghai），每批 1 亿 tokens，限量",
        "点击卡片上的「领取 / Claim」",
        "在确认弹窗核对「开始时间 / 有效期至」后点击「开始体验 / Start using」（自动领取不会点击：两个按钮的位置待真实截图校准）",
        f"看到「领取成功 / You now have access to …」即完成；有效期示例至 {WEEKEND_BUILD_VALIDITY_EXAMPLE} UTC（= Asia/Shanghai 09:00，以客户端为准）；"
        "本看板会从客户端日志自动识别已领记录",
    )
    notes = (
        "Weekend Build：已启用。自动识别客户端日志中的已领记录并防止重复领取；活动卡片的点击路径未校准，"
        "自动 claim 只截图识别、绝不点击，请按入口手动领取。"
    )
    launch_hints = {
        "darwin": "ZCode 入口待确认（本机未验证）",
        "win32": "ZCode 入口待确认（本机未验证）",
        "linux": "系统可执行文件 /usr/bin/zcode",
    }
    ui_profile = {
        "calibrated": True,
        # 校准范围与来源（2026-12-26）：窗口身份 / 时段 / 已领证据 / 文案 已校准；卡片按钮盒与点击路径未校准
        "calibration": {
            "window_identity": "WM_CLASS=zcode, title=ZCode（X 只读查询）",
            "time_window": "周五 21:00 / 周六 00:00 Asia/Shanghai；截止按第一批 ends_at 推定为周一 09:00",
            "claimed_evidence": "客户端日志 billing/balance 记录中的 ZCODE WEEKEND BUILD 计划",
            "ui_text": "已安装客户端字符串表 manualClaimPlan.*（OCR 关键词）",
            "card_region": None,  # 没有真实截图样本：不填坐标
            "click": False,  # 两步点击（领取 → 开始体验）未校准：不点击
        },
        "window_classes": ["zcode"],
        "window_titles": ["ZCode"],
        "launch_wait": 10.0,
        "after_activate_wait": 1.2,
        "verify_wait": 2.0,
        "ocr": {"langs": "eng+chi_sim"},
        # 无导航点击：活动卡片由客户端自己在启动后显示在左下角
        "steps": [],
        # 点击路径未校准：即使识别为可领也不点击（界面巡检始终是只识别模式）
        "allow_claim_click": False,
        "captcha": {
            "region": [0.0, 0.0, 1.0, 1.0],
            "text": ["验证码校验失败", "captcha verification failed", "aliyunCaptcha", "验证码", "captcha", "人机验证", "安全验证"],
        },
        "login": {
            # 只用活动专属文案，避免主界面里的「已登录 / 退出登录」等字样被误判为未登录
            "region": [0.0, 0.0, 1.0, 1.0],
            "text": ["请先登录后再领取", "sign in before claiming", "扫码登录", "登录 / 注册", "sign in / sign up"],
        },
        "button": {
            # 没有活动卡片/确认弹窗的真实截图样本：不填坐标、不填像素阈值（保持 unknown，绝不盲点）。
            # 文案来自客户端字符串表；在 config 中校准 button.region 后 OCR 即可按这些关键词分类。
            "region": None,
            "text": {
                "claimed": [
                    "you have already claimed this plan",
                    "该套餐已经领取过",
                    "already claimed",
                    "claimed",
                    "领取成功",
                    "you now have access to",
                    "已可使用",
                    "ready to use",
                    "已领取",
                    "已领",
                ],
                "sold_out": ["claim quota has been exhausted", "领取名额已用完", "sold out", "已抢完"],
                "unavailable": ["this offer has ended", "活动已结束", "套餐暂不可领取"],
                "claimable": ["limited-time offer", "限时可领取", "claimable trial plan", "可领取的体验套餐", "claim", "领取"],
            },
            "pixel": {},
        },
        # 已领证据：ZCode 桌面端自己的纯文本日志（只读 billing/balance 行）。enabled=false 可关闭。
        "evidence": {"enabled": True, "log_dir": None, "lookback_days": 10},
    }

    def clock(self) -> datetime:
        return datetime.now(ZCODE_TZ)

    # ---- 批次型周期（Hub 看板 / 提醒 / 防重复领取共用） -------------------------
    def claim_period(self, now: datetime) -> tuple[datetime, datetime]:
        """当前批次区间 [最近批次开始, 下一批次开始)，换算到看板本地时区的 naive 时间。"""
        zone = local_zone()
        aware = now.replace(tzinfo=zone) if zone is not None else to_shanghai(now)
        batch, upcoming = latest_batch(aware), next_batch(aware)

        def to_local(moment: datetime) -> datetime:
            return moment.astimezone(zone).replace(tzinfo=None) if zone is not None else to_shanghai(moment).replace(tzinfo=None)

        return to_local(batch.at), to_local(upcoming.at)

    def window_open(self, now: datetime) -> bool:
        zone = local_zone()
        return is_window_open(now.replace(tzinfo=zone) if zone is not None else now)

    # ---- 领取 -------------------------------------------------------------------
    def claim(
        self,
        *,
        dry_run: bool = False,
        tool_config: dict[str, Any] | None = None,
        screenshot_dir: Any = None,
        display: str | None = None,
        backend: Any | None = None,
        ocr: Any | None = None,
    ) -> ClaimOutcome:
        """时段守卫 → 日志已领证据 → 界面只读巡检；任何情况下都不点击领取。"""
        profile = self.effective_profile(tool_config)
        now = self.clock()
        window = evaluate_time_window(now)
        detail: dict[str, Any] = {
            "adapter": self.id,
            "dry_run": bool(dry_run),
            "time_window": window,
            "evidence": None,
            "screenshots": [],
            "actions": [],
            "clicked": False,
            "attempts": 1,
        }

        # 1) 时段守卫：不在可领取时段 → 不启动 GUI、不记录、不算错误
        if not window["window_open"]:
            detail["planned_action"] = plan_action(automation.STATE_CLAIMABLE, dry_run=dry_run, window_is_open=False)
            detail["method"] = "time_window"
            return ClaimOutcome(
                ClaimStatus.NOT_OPEN,
                f"ZCode Weekend Build 当前不在可领取时段（{window['latest_batch']} 的领取已于 {window['activity_ends_at']} 结束；"
                f"下一批次 {window['next_batch']} {window['next_batch_at']}），未启动/未操作客户端",
                detail,
            )

        # 2) 已领证据：客户端日志显示当前批次已有 Weekend Build 计划 → 不操作 GUI
        evidence_cfg = profile.get("evidence") or {}
        evidence = (
            read_plan_evidence(evidence_cfg.get("log_dir"), now, int(evidence_cfg.get("lookback_days", 10) or 10))
            if evidence_cfg.get("enabled", True)
            else {"available": False, "current_batch_claimed": False, "plans": [], "current_batch": None}
        )
        detail["evidence"] = evidence
        if evidence["current_batch_claimed"]:
            plan = next((p for p in evidence["plans"] if any(b["id"] == evidence["current_batch"]["id"] and b["at"] == evidence["current_batch"]["at"] for b in p["batches"])), None)
            detail["method"] = "log_evidence"
            detail["recognized"] = automation.STATE_CLAIMED
            detail["planned_action"] = ACTION_STOP_ALREADY_CLAIMED
            return ClaimOutcome(
                ClaimStatus.ALREADY_CLAIMED,
                f"ZCode Weekend Build 本批次（{evidence['current_batch']['label']}）已领取：客户端日志记录计划 "
                f"{_describe_plan(plan)}；未启动/未操作客户端、未点击",
                detail,
            )

        # 3) 界面只读巡检：激活窗口 + 截图 + OCR 关键词；始终以只识别模式运行，绝不点击
        launch = lambda: self.launch(tool_config or {})  # noqa: E731
        # 通过模块属性调用：测试 patch app.adapters._ui.run_ui_claim 对本适配器同样生效
        outcome = _ui.run_ui_claim(
            profile,
            adapter_id=self.id,
            adapter_name=self.name,
            dry_run=True,
            screenshot_dir=screenshot_dir,
            display=display,
            launch=launch,
            backend=backend,
            ocr=ocr,
        )
        for key, value in outcome.detail.items():
            if key not in detail or key in ("screenshots", "actions"):
                detail[key] = value
        detail["dry_run"] = bool(dry_run)
        detail["clicked"] = False
        state = outcome.state
        action = plan_action(
            state,
            dry_run=dry_run,
            claimed_evidence=False,
            window_is_open=True,
            click_calibrated=profile.get("allow_claim_click", False) is True and (profile.get("button") or {}).get("region") is not None,
        )
        detail.setdefault("state", state)
        detail["planned_action"] = action
        if state == automation.STATE_WOULD_CLAIM and not dry_run:
            # 识别为可领，但两步点击路径未校准：不点击，提示手动领取
            detail["pending_click_calibration"] = True
            message = (
                f"{outcome.message}。自动点击尚未校准（活动卡片「领取」→ 确认弹窗「开始体验」两步，缺真实截图样本），"
                f"请在 ZCode 左下角活动卡片手动领取本批次（{evidence['current_batch']['label']}）"
            )
            return ClaimOutcome(ClaimStatus.UNKNOWN, message, detail)
        if state == automation.STATE_WOULD_CLAIM:
            message = f"{outcome.message}；本批次（{evidence['current_batch']['label']}）请在 ZCode 左下角活动卡片手动领取"
            return ClaimOutcome(ClaimStatus.WOULD_CLAIM, message, detail)
        return ClaimOutcome(_ui._STATUS_MAP.get(state, ClaimStatus.ERROR), outcome.message, detail)


def _describe_plan(plan: dict[str, Any] | None) -> str:
    if not plan:
        return "已领取"
    grants = ", ".join(
        f"{model or 'tokens'} {int(grant):,}" if isinstance(grant, (int, float)) else str(grant)
        for grant, model in zip(plan.get("grant_units") or [], plan.get("models") or [])
    )
    ends = plan.get("ends_at")
    return f"「{plan.get('name')}」{grants} tokens" + (f"，有效期至 {ends}" if ends else "")


register(ZcodeAdapter)

__all__ = [
    "ACTION_CLICK_ONCE",
    "ACTION_STOP_ALREADY_CLAIMED",
    "ACTION_STOP_CLICK_UNCALIBRATED",
    "ACTION_STOP_NEED_CAPTCHA",
    "ACTION_STOP_NEED_LOGIN",
    "ACTION_STOP_NOT_OPEN",
    "ACTION_STOP_NO_RETRY",
    "ACTION_STOP_UNKNOWN",
    "ACTION_WOULD_CLAIM",
    "ACTIVITY_END_HOUR",
    "ACTIVITY_END_WEEKDAY",
    "BatchSlot",
    "CARD_TEXTS",
    "EVIDENCE_MARKER",
    "LOG_FILE_RE",
    "PLAN_NAME_KEYWORD",
    "WEEKEND_BUILD_SLOTS",
    "WEEKEND_BUILD_TOKEN_AMOUNT",
    "WEEKEND_BUILD_VALIDITY_EXAMPLE",
    "ZCODE_TZ",
    "ZcodeAdapter",
    "activity_end",
    "batch_from_plan_id",
    "claim_state_from_text",
    "claimed_in_batch",
    "classify_claim_state",
    "default_log_dir",
    "evaluate_time_window",
    "latest_batch",
    "next_batch",
    "parse_balance_record",
    "plan_action",
    "plan_batches",
    "read_plan_evidence",
    "resolve_claim_button_center",
    "to_shanghai",
    "weekend_build_plans",
    "window_open",
    "is_window_open",
]
