"""用例编排层：CLI 与看板 API 共用同一套操作（状态、标记、余额、打开客户端、提醒）。"""
from __future__ import annotations

import inspect
import time as _time
import webbrowser
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from . import APP_NAME, __version__
from .adapters.custom import load_custom_adapters
from .adapters import (
    ClaimOutcome,
    ClaimStatus,
    BaseAdapter,
    all_adapters,
    get_adapter,
    load_extra_modules,
)
from .automation import DEFAULT_BUDGET_SECONDS
from .config import EXAMPLE_CONFIG_FILE, Config
from .core import build_status, fmt_dt, hhmm, humanize_delta, now_local, parse_hhmm, parse_iso, reminder_datetime, to_iso
from .log import get_logger
from .notify import DEFAULT_POLICY as DEFAULT_NOTIFY_POLICY
from .notify import NotifyConfigError, NotifyResult, build_argv, run_notify
from .redact import redact_obj
from .reliability import RetryPolicy, attach_error, backoff_delay
from .store import Store


@dataclass
class Reminder:
    tool_id: str
    tool_name: str
    kind: str        # claim：到点领取提醒；expiry：积分即将到期提醒
    message: str
    due_at: str      # 计划提醒时间（ISO）
    marker: str      # 写入 store.reminders 的去重标记

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool_id": self.tool_id,
            "tool_name": self.tool_name,
            "kind": self.kind,
            "message": self.message,
            "due_at": self.due_at,
        }


def parse_amount(value: Any) -> float | int:
    """余额校验：必须是 >= 0 的有限数字（接受数字或数字字符串）。"""
    if isinstance(value, bool):
        raise ValueError("余额必须是数字")
    try:
        amount = float(value)
    except (TypeError, ValueError):
        raise ValueError("余额必须是数字") from None
    if amount != amount or amount in (float("inf"), float("-inf")) or amount < 0:
        raise ValueError("余额必须是不小于 0 的有限数字")
    return int(amount) if amount.is_integer() else amount


class ClaimLockError(RuntimeError):
    """另一个 claim 进程正持有锁（或等待后仍未拿到）。"""


class ClaimLock:
    """claim 进程锁：同一数据目录同一时间只允许一个进程操作 GUI（防止 cron 与手动运行并发点击）。

    POSIX 下用 ``fcntl.flock`` 非阻塞独占锁，进程退出（含崩溃）后由内核自动释放；
    不支持 fcntl 的平台退化为无锁（不改变原有行为）。dry-run 不加锁。

    ``wait_seconds`` > 0 时，遇到锁被占用会按指数退避 + 抖动有限等待后再试（等锁是幂等且安全的：
    另一个进程先完成领取后，本进程的“本轮已领”短路会直接放行）；超时仍拿不到才报错。
    默认 0 = 立即返回 error（保持原有行为）。``sleep`` / ``clock`` 可注入以便离线测试。
    """

    LOCK_RETRY = RetryPolicy(attempts=1000, base_delay=0.2, max_delay=1.5, factor=1.5, jitter=0.5)

    def __init__(self, path: Path, *, wait_seconds: float = 0.0, sleep: Callable[[float], None] = _time.sleep, clock: Callable[[], float] = _time.monotonic) -> None:
        self.path = Path(path)
        self.wait_seconds = max(0.0, float(wait_seconds or 0))
        self._sleep = sleep
        self._clock = clock
        self._fh = None
        self.attempts = 0
        self.waited = 0.0

    def _try_acquire(self) -> bool:
        """尝试加锁；成功 True，被占用 False，其它错误抛 ClaimLockError。"""
        try:
            import fcntl  # POSIX only
        except ImportError:  # pragma: no cover - 非 POSIX 平台
            return True
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self.path, "a+", encoding="utf-8")
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as exc:
            if self._fh is not None:
                try:
                    self._fh.close()
                except OSError:
                    pass
                self._fh = None
            if isinstance(exc, BlockingIOError) or getattr(exc, "errno", None) in (11, 35):
                return False
            raise ClaimLockError(f"无法获取 claim 锁 {self.path}：{exc}") from exc

    def __enter__(self) -> "ClaimLock":
        deadline = (self._clock() + self.wait_seconds) if self.wait_seconds > 0 else None
        # 尝试次数也设上限：既保证等待总时长可控，也避免时钟不前进时死循环
        max_attempts = int(self.wait_seconds / 0.1) + 2 if self.wait_seconds > 0 else 1
        retry = 0
        while True:
            self.attempts += 1
            if self._try_acquire():
                return self
            if deadline is None or retry + 1 >= max_attempts or self._clock() >= deadline:
                raise ClaimLockError(f"另一个 claim 进程正在运行（锁文件 {self.path}）")
            retry += 1
            delay = min(backoff_delay(self.LOCK_RETRY, retry), max(0.0, deadline - self._clock()))
            self.waited += delay
            self._sleep(delay)

    def __exit__(self, *exc_info: Any) -> None:
        if self._fh is None:
            return
        try:
            import fcntl

            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        except (ImportError, OSError):
            pass
        try:
            self._fh.close()
        except OSError:
            pass
        self._fh = None


class OpsLock:
    """非阻塞的“一次性任务”互斥锁（调度检查、导出等）：拿不到就跳过本次，绝不排队等待。

    调度线程与 cron 的 ``schedule --run`` 可能同时到点；没有互斥时两边都会算出同一批到期提醒并各发一次。
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._fh = None

    def __enter__(self) -> "OpsLock":
        try:
            import fcntl  # POSIX only
        except ImportError:  # pragma: no cover
            return self
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self.path, "a+", encoding="utf-8")
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if self._fh is not None:
                try:
                    self._fh.close()
                except OSError:
                    pass
                self._fh = None
            if isinstance(exc, BlockingIOError) or getattr(exc, "errno", None) in (11, 35):
                return self  # 被占用：本次跳过
        return self

    def __exit__(self, *exc_info: Any) -> None:
        if self._fh is None:
            return
        try:
            import fcntl

            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        except (ImportError, OSError):
            pass
        try:
            self._fh.close()
        except OSError:
            pass
        self._fh = None

    @property
    def held(self) -> bool:
        return self._fh is not None


URGENT_HOURS = 24  # 剩余不超过 24 小时：紧急
SOON_HOURS = 72  # 剩余不超过 72 小时：临近
EXPIRY_TIER_LABEL = {"expired": "已到期", "urgent": "24 小时内到期", "soon": "3 天内到期", "notice": "3 天以上"}


def expiry_tier(remaining_seconds: float) -> str:
    """临期分级：expired（已到期）/ urgent（≤24h）/ soon（≤72h）/ notice。"""
    if remaining_seconds <= 0:
        return "expired"
    if remaining_seconds <= URGENT_HOURS * 3600:
        return "urgent"
    if remaining_seconds <= SOON_HOURS * 3600:
        return "soon"
    return "notice"


class Hub:
    """持有配置、存储与适配器注册表，提供所有用例方法。clock 可注入以便测试。"""

    def __init__(
        self,
        config: Config,
        store: Store | None = None,
        clock: Callable[[], datetime] | None = None,
        browser: Callable[[str], bool] | None = None,
    ):
        self.config = config
        # 默认时钟在调用时解析（now_local），便于测试冻结时间
        self.clock = clock if clock is not None else now_local
        self.store = store if store is not None else Store(config.data_file)
        self.browser = browser if browser is not None else webbrowser.open
        self.log = get_logger()
        self.dashboard_url: str | None = None
        self._suppress_browser_until = 0.0
        self._notify_sleep: Callable[[float], None] = _time.sleep  # 测试可替换，避免真实等待
        self._lock_sleep: Callable[[float], None] = _time.sleep  # 等锁的退避等待；测试可替换，避免真实等待
        load_extra_modules(config.data.get("adapter_modules") or [])
        load_custom_adapters(config.data.get("custom_adapters"))

    # ---- 查询 ------------------------------------------------------------
    def adapters(self) -> list[BaseAdapter]:
        """启用的适配器（config.json 中 enabled=false 的工具不显示）。"""
        return [a for a in all_adapters() if self.config.tool_config(a.id).get("enabled", True)]

    def tool_config(self, adapter: BaseAdapter) -> dict[str, Any]:
        return self.config.tool_config(adapter.id)

    def name_of(self, tool_id: str) -> str:
        adapter = get_adapter(tool_id)
        if adapter is None:
            raise KeyError(tool_id)
        return adapter.name

    def status(self, tool_id: str, now: datetime | None = None) -> dict[str, Any]:
        adapter = get_adapter(tool_id)
        if adapter is None:
            raise KeyError(tool_id)
        now = now or self.clock()
        return build_status(
            adapter,
            self.store.tool_data(tool_id),
            now=now,
            default_refresh=self.config.default_refresh,
            tool_cfg=self.tool_config(adapter),
        )

    def snapshot(self, now: datetime | None = None) -> dict[str, Any]:
        """看板/CLI 使用的完整状态。"""
        now = now or self.clock()
        tools = [self.status(a.id, now) for a in self.adapters()]
        return {
            "app": APP_NAME,
            "version": __version__,
            "now": to_iso(now),
            "tools": tools,
            "summary": {
                "total": len(tools),
                "claimed": sum(1 for t in tools if t["claimed"]),
                "unclaimed": sum(1 for t in tools if not t["claimed"]),
                "attention": sum(1 for t in tools if t["attention"]),
                # 仅统计每日积分；批次型活动（如 ZCode Weekend Build 的 tokens）单位不同，不计入
                "daily_total": sum(t["daily_amount"] for t in tools if t.get("period_kind", "daily") == "daily"),
            },
            "schedule": self.schedule_info(now),
            "events": self.store.events(50),
            "paths": {
                "config": str(self.config.file_path),
                "config_exists": self.config.exists,
                "example": str(EXAMPLE_CONFIG_FILE),
                "data": str(self.store.path),
                "log": str(self.config.log_file),
            },
            "config_missing": not self.config.exists,
        }

    # ---- 手动记录 --------------------------------------------------------
    def mark_claimed(self, tool_id: str, source: str = "cli") -> tuple[dict[str, Any], bool]:
        """标记本轮已领；本轮已标记过则不重复记录。返回 (状态, 是否新增)。"""
        self.name_of(tool_id)
        now = self.clock()
        status = self.status(tool_id, now)
        if status["claimed"]:
            return status, False
        self.store.add_claim(tool_id, to_iso(now), source)
        self.store.set_attention(tool_id, None)
        self.store.add_event("info", "claimed", f"{status['name']}：已标记领取 +{status['daily_amount']}", tool_id, to_iso(now))
        self.log.info("%s：已标记领取（%s）", status["name"], source)
        return self.status(tool_id, now), True

    def unclaim(self, tool_id: str) -> int:
        """撤销本轮标记（删除当前周期内的领取记录与点击台账），返回删除条数。"""
        status = self.status(tool_id)
        removed = self.store.remove_claims_since(tool_id, status["period_start"])
        # 撤销标记同时清空本轮点击台账：用户明确要求“当作没领过”，下次 claim 才会重新点击
        self.store.remove_clicks_since(tool_id, status["period_start"])
        if removed:
            self.store.set_attention(tool_id, None)
            self.store.add_event("info", "unclaimed", f"{status['name']}：已撤销本轮标记", tool_id)
            self.log.info("%s：已撤销本轮标记", status["name"])
        return removed

    def set_balance(self, tool_id: str, amount: Any, *, unit: str | None = None, source: str = "manual", verified: bool = False) -> dict[str, Any]:
        """记录余额。默认是用户手动录入（未核验）；``verified=True`` 只对非手动来源生效。"""
        self.name_of(tool_id)
        value = parse_amount(amount)
        self.store.set_balance(tool_id, value, to_iso(self.clock()), source=source, unit=unit, verified=verified and source != "manual")
        return self.status(tool_id)

    def clear_attention(self, tool_id: str) -> dict[str, Any]:
        status = self.status(tool_id)
        self.store.set_attention(tool_id, None)
        self.store.add_event("info", "attention_cleared", f"{status['name']}：已确认手动处理完成", tool_id)
        return self.status(tool_id)

    # ---- 打开客户端 / 自动领取 -------------------------------------------
    def open(self, tool_id: str) -> dict[str, Any]:
        adapter = get_adapter(tool_id)
        if adapter is None:
            raise KeyError(tool_id)
        outcome = adapter.launch(self.tool_config(adapter))
        (self.log.info if outcome.ok else self.log.warning)("打开客户端 %s：%s（%s）", adapter.name, outcome.message, outcome.kind)
        self.store.add_event("info" if outcome.ok else "warning", "open", outcome.message, tool_id)
        return {**outcome.to_dict(), "tool_id": tool_id}

    # ---- 可靠性设置（config.json 的 claim 段，缺省保守） ---------------------
    def claim_settings(self) -> dict[str, Any]:
        section = self.config.data.get("claim")
        section = section if isinstance(section, dict) else {}
        budget = section.get("budget_seconds")
        return {
            "lock_wait_seconds": max(0.0, float(section.get("lock_wait_seconds") or 0.0)),
            "budget_seconds": float(budget) if isinstance(budget, (int, float)) and not isinstance(budget, bool) and budget > 0 else DEFAULT_BUDGET_SECONDS,
        }

    def _lock(self, name: str) -> Path:
        return self.config.data_file.parent / name

    def claim(self, tool_id: str, *, dry_run: bool = False, allow_repeat_click: bool = False) -> ClaimOutcome:
        """调用适配器的领取实现并统一处理结果（见 base.BaseAdapter.claim 的契约）。

        遇到 NEED_LOGIN / NEED_CAPTCHA / UNKNOWN / ERROR：只记录“需人工处理”并写日志与看板提醒，
        立即停止，不重试、不绕过验证码。dry_run=True 时只导航/识别，不点击也不写 store。

        防重复领取（2026-12-26 加固，适用于 WorkBuddy / Qoder / Trae 的自动领取循环）：
        1. 本轮已有领取记录（store）→ 直接返回 already_claimed，不启动/不操作 GUI；
        2. 进程锁：真实 claim 期间持有数据目录下的 ``claim.lock``，另一个 claim 进程在运行时返回
           error（不并发操作 GUI）；``claim.lock_wait_seconds`` > 0 时先按退避 + 抖动有限等待；dry-run 不加锁；
        3. 点击台账：真实领取点击会记入 ``store.clicks``。同一领取周期内已点击过且没有得到
           success / already_claimed（例如 2026-12-25 WorkBuddy“实际领到但验证失败”），再次 claim
           只做“导航 + 识别”不再点击；仍显示可领时标记需处理。只有显式 ``allow_repeat_click=True``
           （CLI ``--retry-click``）或撤销本轮标记（``mark --undo``，会清空台账）才会再点击。

        时间预算：``tools.<id>.ui_profile.budget_seconds`` > ``claim.budget_seconds`` > 默认 120 秒；
        激活窗口到点击领取之间超过预算即停止且不点击（``reason_code=timeout``）。
        每个非 ok 结果都带 ``detail.error = {code, category, retryable, label}``（见 reliability.classify_outcome）。
        """
        adapter = get_adapter(tool_id)
        if adapter is None:
            raise KeyError(tool_id)
        now = self.clock()
        status = self.status(tool_id, now)
        if status["claimed"] and not dry_run:
            return ClaimOutcome(ClaimStatus.ALREADY_CLAIMED, f"{adapter.name} 本轮已领取，下次刷新 {fmt_dt(status['next_refresh_at'])}")

        settings = self.claim_settings()
        tool_cfg = self.tool_config(adapter)
        budget = (tool_cfg.get("ui_profile") or {}).get("budget_seconds") or settings["budget_seconds"]
        prior_clicks = [] if dry_run else self.store.clicks_since(tool_id, status["period_start"])
        repeat_blocked = bool(prior_clicks) and not allow_repeat_click
        kwargs = {
            "dry_run": dry_run or repeat_blocked,  # 本轮点过 → 只识别不点击
            "tool_config": tool_cfg,
            "screenshot_dir": self.config.data_file.parent / "screenshots",
            "budget_seconds": budget,
        }
        lock: ClaimLock | None = None
        short_circuited: ClaimOutcome | None = None
        try:
            if dry_run:
                outcome = self._invoke_claim(adapter, kwargs)
            else:
                lock = ClaimLock(self._lock("claim.lock"), wait_seconds=settings["lock_wait_seconds"], sleep=self._lock_sleep)
                with lock:
                    # 等锁期间另一个进程可能已经领到：拿到锁后再核对一次“本轮已领”，命中就直接短路、不操作 GUI
                    latest = self.status(tool_id, self.clock())
                    if latest["claimed"]:
                        short_circuited = ClaimOutcome(ClaimStatus.ALREADY_CLAIMED, f"{adapter.name} 本轮已领取，下次刷新 {fmt_dt(latest['next_refresh_at'])}")
                        outcome = short_circuited
                    else:
                        outcome = self._invoke_claim(adapter, kwargs)
        except ClaimLockError as exc:
            # 拿不到锁：立即返回，不记录“需处理”、不写点击台账（另一个进程正在处理同一工具）
            outcome = ClaimOutcome(ClaimStatus.ERROR, f"{adapter.name} 已跳过：{exc}（不并发操作 GUI，稍后再试）", {"lock_skipped": True})
            if lock is not None and lock.wait_seconds > 0:
                outcome.detail["lock_waited_seconds"] = round(lock.waited, 3)
                outcome.detail["lock_attempts"] = lock.attempts
            return attach_error(outcome)
        except Exception as exc:  # 适配器实现缺陷不能拖垮看板
            outcome = ClaimOutcome(ClaimStatus.ERROR, f"适配器执行异常：{exc}", {"reason_code": "adapter_error"})
        if short_circuited is not None:
            return short_circuited
        if not isinstance(outcome.detail, dict):
            outcome.detail = {}
        outcome.detail.setdefault("dry_run", dry_run)

        at = to_iso(now)
        if repeat_blocked:
            outcome.detail["dry_run"] = True
            outcome.detail["recognition_only"] = True
            outcome.detail["prior_clicks"] = prior_clicks
        if dry_run:
            attach_error(outcome)
            self.log.info("%s（dry-run，仅导航识别不点击）：%s", adapter.name, outcome.message)
            return outcome
        if outcome.detail.get("clicked") and not repeat_blocked:
            self.store.add_click(tool_id, at, status["period_start"], outcome.status.value)

        if outcome.status is ClaimStatus.NOT_OPEN:
            self.log.info("%s：%s", adapter.name, outcome.message)
            return outcome
        if repeat_blocked and outcome.status is ClaimStatus.WOULD_CLAIM:
            # 本轮已自动点击过且未验证成功，界面仍显示可领：不再点击，交人工确认
            message = (
                f"{adapter.name} 本轮已自动点击过 {len(prior_clicks)} 次且未验证成功，界面仍显示可领取："
                f"为防止重复领取不再自动点击。请人工确认是否已到账（已到账可执行 python3 -m app mark {tool_id}）；"
                f"确认未到账可执行 python3 -m app claim {tool_id} --retry-click 再点击一次"
            )
            outcome.detail["repeat_click_blocked"] = True
            attach_error(outcome)
            self._set_attention(tool_id, "repeat_click_blocked", message, at, outcome)
            self.log.warning("%s 本轮已点击过，不再重复点击：%s", adapter.name, message)
            return ClaimOutcome(ClaimStatus.UNKNOWN, message, outcome.detail)
        if outcome.status in (ClaimStatus.SUCCESS, ClaimStatus.ALREADY_CLAIMED):
            if not status["claimed"]:
                self.store.add_claim(tool_id, at, "auto")
            self.store.set_attention(tool_id, None)
            code = "auto_claimed" if outcome.status is ClaimStatus.SUCCESS else "auto_already_claimed"
            amount = getattr(adapter, "amount_label", "") or f"+{adapter.daily_amount}"
            message = (
                f"{adapter.name}：适配器报告领取成功 {amount}"
                if outcome.status is ClaimStatus.SUCCESS
                else f"{adapter.name}：适配器识别为本轮已领取，已记录（未重复点击）"
            )
            self.store.add_event("info", code, message, tool_id, at)
            self.log.info("%s", message)
        elif outcome.status in (ClaimStatus.NEED_LOGIN, ClaimStatus.NEED_CAPTCHA, ClaimStatus.UNKNOWN, ClaimStatus.ERROR):
            attach_error(outcome)
            reason = outcome.status.value
            state = outcome.detail.get("state")
            if state in ("sold_out", "unavailable", "rate_limited"):
                reason = state  # 看板上区分“名额已用完/活动已结束/被限流”与一般的识别不确定
            self._set_attention(tool_id, reason, outcome.message, at, outcome)
            self.log.warning("%s 需要手动处理（已停止，不会自动重试或绕过验证码）：%s", adapter.name, outcome.message)
        else:
            self.log.info("%s：%s", adapter.name, outcome.message)
        return outcome

    def _set_attention(self, tool_id: str, reason: str, message: str, at: str, outcome: ClaimOutcome) -> None:
        """写“需处理”与事件；``detail.error``（稳定错误码 / 类别 / 可否重试）一并落盘，供统计与调度使用。"""
        error = outcome.detail.get("error") if isinstance(outcome.detail, dict) else None
        info = {"reason": reason, "message": message, "at": at}
        detail: dict[str, Any] = {"reason": reason}
        if isinstance(error, dict):
            info.update({"code": error.get("code"), "category": error.get("category"), "retryable": bool(error.get("retryable"))})
            detail.update({"code": error.get("code"), "category": error.get("category"), "retryable": bool(error.get("retryable"))})
        self.store.set_attention(tool_id, info)
        name = self.name_of(tool_id)
        self.store.add_event("warning", "attention", f"{name} 需要手动处理：{message}", tool_id, at, detail)

    def run_claims(self, tool_ids: list[str] | None = None, *, dry_run: bool = False, allow_repeat_click: bool = False) -> list[ClaimOutcome]:
        """依次对多个工具执行 claim（``claim --all`` 的用例层）：单工具异常隔离，并记录一条运行摘要。

        运行摘要 ``runs``（工具 ID / 状态 / 错误码，不含截图路径与 OCR 文本）是调度“错过窗口补跑判定”
        的依据：上次运行之后才到点、且仍未领的工具才会被判为需要补跑。
        """
        targets = list(tool_ids) if tool_ids is not None else [adapter.id for adapter in self.adapters()]
        results: list[ClaimOutcome] = []
        for tool_id in targets:
            try:
                results.append(self.claim(tool_id, dry_run=dry_run, allow_repeat_click=allow_repeat_click))
            except Exception as exc:  # 不重试：下一轮由用户或定时器再次运行
                results.append(ClaimOutcome(ClaimStatus.ERROR, f"处理失败：{exc}", {"reason_code": "adapter_error"}))
        summary: dict[str, Any] = {}
        for tool_id, outcome in zip(targets, results):
            attach_error(outcome)
            error = outcome.detail.get("error") if isinstance(outcome.detail, dict) else None
            summary[tool_id] = {"status": outcome.status.value, "code": error.get("code") if isinstance(error, dict) else ""}
        attempted = any(outcome.status is not ClaimStatus.NOT_OPEN for outcome in results)
        if not dry_run and attempted:
            # dry-run 不写任何记录（保持“只识别不落盘”的承诺）；全部“未开放”等于没发生任何尝试，也不写
            self.store.add_run({"at": to_iso(self.clock()), "dry_run": False, "mode": "claim", "tools": targets, "results": summary})
            self._notify_failures(targets, results)  # 默认关闭；通知失败不影响返回的领取结果
        return results

    def _notify_failures(self, targets: list[str], results: list[ClaimOutcome]) -> list[NotifyResult]:
        """自动领取出现失败 / 需处理项时投递通知：``schedule.notify_failure`` 为 true 且配置了 ``notify_command`` 才启用。

        每个失败工具一条；``event_id`` = failure:<工具>:<运行时刻>，接收方可据此去重。
        载荷（状态、错误码、消息）经 ``redact`` 脱敏后以 JSON 写入通知命令的标准输入。
        """
        sched = self.config.schedule
        spec = sched.get("notify_command")
        if not spec or not sched.get("notify_failure"):
            return []
        at = to_iso(self.clock())
        sent: list[NotifyResult] = []
        for tool_id, outcome in zip(targets, results):
            if outcome.ok or outcome.status is ClaimStatus.NOT_OPEN:
                continue
            name = self.name_of(tool_id)
            error = outcome.detail.get("error") if isinstance(outcome.detail, dict) else None
            label = (error or {}).get("label")
            message = f"{name} 自动领取未成功：{outcome.status.value}" + (f"（{label}）" if label else "")
            reminder = Reminder(tool_id, name, "failure", message, at, at)
            payload = redact_obj(
                {"event": "claim_failed", "tool": tool_id, "name": name, "status": outcome.status.value, "code": (error or {}).get("code"), "message": outcome.message, "at": at}
            )
            sent.append(self._notify(spec, reminder, payload=payload))
        return sent

    @staticmethod
    def _invoke_claim(adapter: BaseAdapter, kwargs: dict[str, Any]) -> ClaimOutcome:
        """只传适配器 claim() 实际接受的参数，兼容旧式无参适配器。"""
        try:
            params = inspect.signature(adapter.claim).parameters
        except (TypeError, ValueError):
            return adapter.claim()
        accepts_kwargs = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
        call_kwargs = {key: value for key, value in kwargs.items() if accepts_kwargs or key in params}
        return adapter.claim(**call_kwargs)

    # ---- 调度 / 提醒 ------------------------------------------------------
    def suppress_browser_for(self, seconds: float) -> None:
        """启动看板时已自动打开浏览器，短时间内避免补提醒再开一个标签页。"""
        self._suppress_browser_until = _time.monotonic() + seconds

    def schedule_info(self, now: datetime | None = None) -> dict[str, Any]:
        sched = self.config.schedule
        now = now or self.clock()
        enabled = bool(sched.get("enabled", True))
        items = []
        for adapter in self.adapters():
            status = self.status(adapter.id, now)
            # 批次型活动：每个批次开始时提醒一次（不按每日 remind_at）；全局提醒时间为空时同样不提醒
            batch = bool(getattr(adapter, "remind_at_period_start", False)) and not self._per_tool_remind(adapter.id)
            remind_at = self._remind_at(adapter.id)
            items.append(
                {
                    "id": adapter.id,
                    "name": adapter.name,
                    "remind_at": ("批次开始" if batch and remind_at is not None else remind_at),
                    "claimed": status["claimed"],
                    "period_start": status["period_start"],
                    "window_open": status.get("window_open"),
                    "next_reminder_at": self._next_reminder_at(adapter, status, now) if enabled else None,
                }
            )
        return {
            "enabled": enabled,
            "remind_at": hhmm(parse_hhmm(sched.get("remind_at"))),
            "remind_per_tool": dict(sched.get("remind_per_tool") or {}),
            "catch_up": bool(sched.get("catch_up", True)),
            "grace_minutes": sched.get("grace_minutes"),
            "tick_seconds": sched.get("tick_seconds"),
            "open_dashboard": bool(sched.get("open_dashboard", True)),
            "open_clients": bool(sched.get("open_clients", False)),
            "notify_command_configured": bool(sched.get("notify_command")),
            "dashboard_url": self.dashboard_url or sched.get("dashboard_url"),
            "items": items,
        }

    def _remind_at(self, tool_id: str) -> str | None:
        sched = self.config.schedule
        value = (sched.get("remind_per_tool") or {}).get(tool_id) or sched.get("remind_at")
        return hhmm(parse_hhmm(value))

    def _per_tool_remind(self, tool_id: str) -> bool:
        return bool((self.config.schedule.get("remind_per_tool") or {}).get(tool_id))

    def _claim_due_at(self, adapter: BaseAdapter, status: dict[str, Any]) -> datetime | None:
        """本轮“可领取提醒”的计划时刻；None = 本轮不提醒（无提醒时间，或批次型活动当前不在可领取时段）。"""
        if status.get("window_open") is False:
            return None
        remind_at = parse_hhmm(self._remind_at(adapter.id))
        if remind_at is None:
            return None
        if getattr(adapter, "remind_at_period_start", False) and not self._per_tool_remind(adapter.id):
            return parse_iso(status["period_start"])  # 批次开始即提醒
        return reminder_datetime(parse_iso(status["period_start"]), remind_at)

    def _next_round_due_at(self, adapter: BaseAdapter, status: dict[str, Any]) -> datetime | None:
        """下一轮（下一周期开始后）的提醒时刻；None = 下一轮也不提醒。"""
        remind_at = parse_hhmm(self._remind_at(adapter.id))
        if remind_at is None:
            return None
        end = parse_iso(status["period_end"])
        if getattr(adapter, "remind_at_period_start", False) and not self._per_tool_remind(adapter.id):
            return end
        return reminder_datetime(end, remind_at)

    def _next_reminder_at(self, adapter: BaseAdapter, status: dict[str, Any], now: datetime) -> str | None:
        due = self._claim_due_at(adapter, status)
        if due is None:
            return None
        fired = self.store.reminder_marker(adapter.id, "claim") == status["period_start"]
        if not status["claimed"] and not fired:
            if due > now or self._is_due(now, due):
                # 未来到点；或已错过但按 catch_up 规则会补提醒（记为“现在”）
                return to_iso(max(due, now))
        upcoming = self._next_round_due_at(adapter, status)
        return to_iso(upcoming) if upcoming else None

    def _is_due(self, now: datetime, due_at: datetime) -> bool:
        sched = self.config.schedule
        if now < due_at:
            return False
        if sched.get("catch_up", True):
            return True
        return now <= due_at + timedelta(minutes=float(sched.get("grace_minutes", 120)))

    def expiry_hours(self, tool_id: str) -> float:
        """临期提醒阈值（小时）：``tools.<id>.expiry_remind_hours`` 优先，其次 ``schedule.expiry_remind_hours``（默认 24）。"""
        value = self.config.tool_config(tool_id).get("expiry_remind_hours") or self.config.schedule.get("expiry_remind_hours", 24)
        try:
            return float(value)
        except (TypeError, ValueError):
            return 24.0

    def expiry_list(self, hours: float | None = None, now: datetime | None = None) -> dict[str, Any]:
        """即将到期 / 已到期的积分清单（纯计算：只按本地记录推算，不发提醒、不打开客户端）。

        ``hours`` 为空时每个工具用各自的阈值（见 ``expiry_hours``）；返回按剩余时间从短到长排序。
        """
        now = now or self.clock()
        items: list[dict[str, Any]] = []
        for adapter in self.adapters():
            status = self.status(adapter.id, now)
            if not status["expires_at"]:
                continue
            limit = float(hours) if hours is not None else self.expiry_hours(adapter.id)
            remaining = (parse_iso(status["expires_at"]) - now).total_seconds()
            if remaining > limit * 3600:
                continue
            tier = expiry_tier(remaining)
            items.append(
                {
                    "tool_id": adapter.id,
                    "name": adapter.name,
                    "expires_at": status["expires_at"],
                    "seconds_to_expire": int(remaining),
                    "remaining": humanize_delta(remaining),
                    "expired": remaining <= 0,
                    "tier": tier,
                    "tier_label": EXPIRY_TIER_LABEL[tier],
                    # 本轮这次领取的到期提醒是否已经发过（提醒去重标记 == 本轮领取时间）
                    "reminded": bool(status["claimed_today_at"]) and self.store.reminder_marker(adapter.id, "expiry") == status["claimed_today_at"],
                    "threshold_hours": limit,
                    "balance": status.get("balance"),
                }
            )
        items.sort(key=lambda item: item["seconds_to_expire"])
        return {
            "now": to_iso(now),
            "hours": hours,
            "items": items,
            "count": len(items),
            "expired": sum(1 for item in items if item["expired"]),
        }

    def due_reminders(self, now: datetime | None = None) -> list[Reminder]:
        """计算当前应触发的提醒（不执行）。每个工具每轮只提醒一次。"""
        sched = self.config.schedule
        if not sched.get("enabled", True):
            return []
        now = now or self.clock()
        due: list[Reminder] = []
        for adapter in self.adapters():
            tool_id = adapter.id
            status = self.status(tool_id, now)

            if not status["claimed"]:
                due_at = self._claim_due_at(adapter, status)
                if due_at is not None:
                    marker = self.store.reminder_marker(tool_id, "claim")
                    if marker != status["period_start"] and self._is_due(now, due_at):
                        message = getattr(adapter, "claim_reminder_text", "") or (
                            f"{adapter.name} 可领取每日 {adapter.daily_amount} 积分（{status['effective_refresh_time']} 刷新）——"
                            "仅提醒，不会自动领取；请打开客户端按入口步骤手动完成。"
                        )
                        due.append(Reminder(tool_id, adapter.name, "claim", message, to_iso(due_at), status["period_start"]))

            if status["expires_at"]:
                expires_at = parse_iso(status["expires_at"])
                warn_before = timedelta(hours=self.expiry_hours(tool_id))
                key = status["claimed_today_at"]
                if (
                    self.store.reminder_marker(tool_id, "expiry") != key
                    and now >= expires_at - warn_before
                    and now < expires_at
                ):
                    due.append(
                        Reminder(
                            tool_id,
                            adapter.name,
                            "expiry",
                            f"{adapter.name} 本轮领取的积分将于 {fmt_dt(expires_at)} 到期，请及时使用。",
                            to_iso(expires_at - warn_before),
                            key,
                        )
                    )
        return due

    def check_and_remind(self, now: datetime | None = None) -> list[Reminder]:
        """调度线程与 ``schedule --run`` 的入口：触发所有到期提醒并写入去重标记。

        同一批到期的提醒只打开一次看板，避免同时弹出多个标签页。
        互斥：持有数据目录下的 ``schedule.lock`` 才处理（非阻塞，拿不到说明另一个调度进程正在跑，
        本次直接跳过）；触发前再核对一次去重标记，保证每个工具每轮只提醒一次。"""
        with OpsLock(self._lock("schedule.lock")) as lock:
            if not lock.held:
                self.log.debug("另一个调度进程正在处理到期提醒，本次跳过")
                return []
            fired = []
            for reminder in self.due_reminders(now):
                if self.store.reminder_marker(reminder.tool_id, reminder.kind) == reminder.marker:
                    continue  # 等锁期间已被另一个进程触发
                self.fire(reminder, open_dashboard=False)
                self.store.set_reminder_marker(reminder.tool_id, reminder.kind, reminder.marker)
                fired.append(reminder)
            if fired and self.config.schedule.get("open_dashboard", True):
                url = self.dashboard_url or self.config.schedule.get("dashboard_url")
                if url:
                    self._open_url(url)
            return fired

    def fire(self, reminder: Reminder, *, open_dashboard: bool = True) -> None:
        """到点动作：记录提醒事件 + 写日志；可选 桌面通知 / 打开看板 / 打开客户端。绝不自动登录或领取。"""
        sched = self.config.schedule
        level = "info" if reminder.kind == "claim" else "warning"
        self.store.add_event(level, f"reminder_{reminder.kind}", reminder.message, reminder.tool_id, to_iso(self.clock()))
        self.log.info("定时提醒：%s", reminder.message)

        notify = sched.get("notify_command")
        if notify:
            self._notify(notify, reminder)
        if open_dashboard and sched.get("open_dashboard", True):
            url = self.dashboard_url or sched.get("dashboard_url")
            if url:
                self._open_url(url)
        if sched.get("open_clients"):
            adapter = get_adapter(reminder.tool_id)
            if adapter is not None:
                outcome = adapter.launch(self.tool_config(adapter))
                self.log.info("定时提醒打开客户端（%s）：%s", outcome.kind, outcome.message)

    def _open_url(self, url: str) -> None:
        if _time.monotonic() < self._suppress_browser_until:
            self.log.debug("启动阶段已打开看板，跳过重复打开")
            return
        try:
            if not self.browser(url):
                self.log.info("未找到可用浏览器，请手动打开 %s", url)
        except Exception as exc:
            self.log.warning("打开浏览器失败：%s", exc)

    def _notify(self, spec: Any, reminder: Reminder, *, payload: dict[str, Any] | None = None) -> NotifyResult:
        """执行用户配置的桌面通知命令（不经 shell；支持 {tool} {name} {message} {event_id} 占位符，替换值已脱敏）。

        ``event_id`` = 提醒类型:工具:周期标记，同一轮提醒的多次投递带同一个 ID，接收方可据此去重。
        投递失败按 ``schedule.notify_retry``（默认 2 次尝试）退避重试，仍失败只记录 warning。
        """
        try:
            replace = {
                "{tool}": reminder.tool_id,
                "{name}": reminder.tool_name,
                "{message}": reminder.message,
                "{event_id}": f"{reminder.kind}:{reminder.tool_id}:{reminder.marker}",
            }
            argv = build_argv(spec, replace)
        except NotifyConfigError as exc:
            self.log.warning("%s", exc)
            return NotifyResult(error=str(exc))
        if not argv:
            return NotifyResult(error="通知命令为空")
        policy = RetryPolicy.from_config(self.config.schedule.get("notify_retry")) if self.config.schedule.get("notify_retry") else DEFAULT_NOTIFY_POLICY
        result = run_notify(argv, policy=policy, payload=payload, sleep=self._notify_sleep)
        if not result.ok:
            self.log.warning("通知命令投递失败（尝试 %d 次）：%s", result.attempts, result.error)
        return result


__all__ = ["ClaimLock", "ClaimLockError", "Hub", "OpsLock", "Reminder", "parse_amount"]
