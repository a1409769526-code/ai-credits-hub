"""配置加载：内置默认值 + config.json 深合并，路径解析与校验。

查找顺序：``--config`` 参数 > 环境变量 ``AICH_CONFIG`` > 项目目录下 ``config.json``。
配置文件不存在时使用默认值照常运行（看板会提示运行 ``python3 -m app init`` 生成）。
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

from .core import parse_hhmm

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_FILE = PROJECT_ROOT / "config.json"
EXAMPLE_CONFIG_FILE = PROJECT_ROOT / "config.example.json"
CONFIG_ENV = "AICH_CONFIG"
DATA_ENV = "AICH_DATA_FILE"
LOG_ENV = "AICH_LOG_FILE"

TOOL_DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "launch_command": "",
    "launch_args": [],
    "launch_url": "",
    "expiry_days": None,
    "ui_profile": {},
    "expiry_remind_hours": None,  # 覆盖 schedule.expiry_remind_hours（临期提醒阈值，小时）
}

DEFAULTS: dict[str, Any] = {
    "data_file": "data/credits.json",
    "log_file": "data/app.log",
    "server": {"host": "127.0.0.1", "port": 8765, "open_browser": True},
    "default_refresh_time": "00:00",
    "adapter_modules": [],
    "schedule": {
        "enabled": True,
        "remind_at": "10:05",
        "remind_per_tool": {},
        "catch_up": True,
        "grace_minutes": 120,
        "tick_seconds": 30,
        "open_dashboard": True,
        "open_clients": False,
        "notify_command": "",
        "dashboard_url": "http://127.0.0.1:8765/",
        "expiry_remind_hours": 24,
        # 调度计划（app/planning.py；只计算与预览，不执行领取）
        "claim_at": "10:10",  # 每日领取运行时刻（看板时区）；空字符串 = 不为每日型工具排计划
        "claim_per_tool": {},  # 按工具覆盖，如 {"trae-cn": "00:10"}
        "claim_jitter_seconds": 0,  # 下次运行附加 [0, N] 秒的按日期播种抖动
        "claim_catch_up": True,  # 错过窗口后是否判定为需要补跑
        "claim_grace_minutes": 0,  # > 0：超过计划时刻这么多分钟就不再补跑
        "batch_offset_minutes": 5,  # 批次型：批次开始后多少分钟运行
        "notify_failure": False,  # 自动领取失败时是否调用 notify_command（载荷已脱敏；默认关闭）
    },
    "tools": {
        # zcode（Weekend Build）已校准并默认启用：只识别客户端日志中的已领记录并防止重复领取，
        # 界面巡检绝不点击。需要关闭时在 config.json 写 tools.zcode.enabled=false。
        "zcode": {"enabled": True},
    },
    # 领取流程的可靠性设置：锁被占用时的有限等待（0 = 立即返回 error）、单工具时间预算（秒）
    "claim": {"lock_wait_seconds": 0.0, "budget_seconds": 120.0},
}


class ConfigError(Exception):
    """配置文件格式或取值错误。"""


def deep_merge(base: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
    """递归合并字典；override 中的非字典值整体覆盖 base。"""
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def expand_path(value: Any, base: Path = PROJECT_ROOT) -> Path:
    """展开 ``~`` 与环境变量；相对路径按 base 解析。"""
    text = os.path.expandvars(os.path.expanduser(str(value)))
    path = Path(text)
    return path if path.is_absolute() else base / path


def _from_cwd(value: Any) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(str(value))))


def resolve_config_path(explicit: Any = None) -> Path:
    if explicit:
        return _from_cwd(explicit)
    env = os.environ.get(CONFIG_ENV)
    if env:
        return _from_cwd(env)
    return DEFAULT_CONFIG_FILE


class Config:
    def __init__(self, data: dict[str, Any], file_path: Path, *, exists: bool):
        self.data = data
        self.file_path = Path(file_path)
        self.exists = exists
        self.warnings: list[str] = []
        self._data_override: Path | None = None
        self._log_override: Path | None = None

    # ---- 常用段落 --------------------------------------------------------
    @property
    def server(self) -> dict[str, Any]:
        return self.data["server"]

    @property
    def schedule(self) -> dict[str, Any]:
        return self.data["schedule"]

    @property
    def default_refresh(self) -> Any:
        return self.data.get("default_refresh_time")

    def tool_config(self, tool_id: str) -> dict[str, Any]:
        """某个工具的配置：内置默认值 + 用户在 tools.<id> 下的覆盖（忽略 `_` 开头的注释键）。"""
        user = self.data.get("tools", {}).get(tool_id) or {}
        return {**TOOL_DEFAULTS, **{k: v for k, v in user.items() if not str(k).startswith("_")}}

    # ---- 路径 ------------------------------------------------------------
    @property
    def data_file(self) -> Path:
        if self._data_override is not None:
            return self._data_override
        env = os.environ.get(DATA_ENV)
        return _from_cwd(env) if env else expand_path(self.data.get("data_file") or DEFAULTS["data_file"])

    @property
    def log_file(self) -> Path | None:
        if self._log_override is not None:
            return self._log_override
        env = os.environ.get(LOG_ENV)
        value = env or self.data.get("log_file")
        return _from_cwd(env) if env else (expand_path(value) if value else None)

    def set_data_file(self, path: Any) -> None:
        self._data_override = _from_cwd(path)

    def set_log_file(self, path: Any) -> None:
        self._log_override = _from_cwd(path)

    # ---- 校验 ------------------------------------------------------------
    def validate(self) -> list[str]:
        """校验取值类型；硬错误抛 ConfigError，软问题收集到 warnings 并返回。"""
        d = self.data
        server = d.get("server")
        if not isinstance(server, dict):
            raise ConfigError("server 必须是对象")
        if not isinstance(server.get("host"), str) or not server["host"].strip():
            raise ConfigError("server.host 必须是非空字符串")
        port = server.get("port")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ConfigError("server.port 必须是 1-65535 的整数")
        if not isinstance(server.get("open_browser"), bool):
            raise ConfigError("server.open_browser 必须是 true/false")

        sched = d.get("schedule")
        if not isinstance(sched, dict):
            raise ConfigError("schedule 必须是对象")
        for key in ("enabled", "catch_up", "open_dashboard", "open_clients"):
            if not isinstance(sched.get(key), bool):
                raise ConfigError(f"schedule.{key} 必须是 true/false")
        for label, container in (("schedule.remind_at", sched), ("default_refresh_time", d)):
            try:
                parse_hhmm(container.get(label.split(".")[-1]))
            except ValueError as exc:
                raise ConfigError(f"{label}: {exc}") from exc
        per_tool = sched.get("remind_per_tool")
        if not isinstance(per_tool, dict):
            raise ConfigError("schedule.remind_per_tool 必须是对象，例如 {\"qoder-cn\": \"10:05\"}")
        for tool_id, value in per_tool.items():
            try:
                parse_hhmm(value)
            except ValueError as exc:
                raise ConfigError(f"schedule.remind_per_tool.{tool_id}: {exc}") from exc
        for key in ("tick_seconds", "grace_minutes", "expiry_remind_hours"):
            value = sched.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise ConfigError(f"schedule.{key} 必须是正数")
        notify = sched.get("notify_command")
        if not (notify is None or notify == "" or isinstance(notify, str) or _is_str_list(notify)):
            raise ConfigError("schedule.notify_command 必须是字符串或字符串数组")
        if not isinstance(sched.get("dashboard_url"), str):
            raise ConfigError("schedule.dashboard_url 必须是字符串")
        _validate_retry(sched.get("notify_retry"), "schedule.notify_retry")
        claim_at = sched.get("claim_at", DEFAULTS["schedule"]["claim_at"])
        if claim_at not in (None, ""):
            try:
                parse_hhmm(claim_at)
            except ValueError as exc:
                raise ConfigError(f"schedule.claim_at: {exc}") from exc
        per_tool_claim = sched.get("claim_per_tool", {})
        if not isinstance(per_tool_claim, dict):
            raise ConfigError("schedule.claim_per_tool 必须是对象，例如 {\"trae-cn\": \"00:10\"}")
        for tool_id, value in per_tool_claim.items():
            try:
                parse_hhmm(value)
            except ValueError as exc:
                raise ConfigError(f"schedule.claim_per_tool.{tool_id}: {exc}") from exc
        if not isinstance(sched.get("claim_catch_up", True), bool):
            raise ConfigError("schedule.claim_catch_up 必须是 true/false")
        if not isinstance(sched.get("notify_failure", False), bool):
            raise ConfigError("schedule.notify_failure 必须是 true/false")
        for key in ("claim_jitter_seconds", "claim_grace_minutes", "batch_offset_minutes"):
            value = sched.get(key, 0)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                raise ConfigError(f"schedule.{key} 必须是不小于 0 的数字")

        claim = d.get("claim")
        if claim is None:
            claim = {}
        if not isinstance(claim, dict):
            raise ConfigError("claim 必须是对象")
        for key in ("lock_wait_seconds", "budget_seconds"):
            value = claim.get(key, DEFAULTS["claim"][key])
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                raise ConfigError(f"claim.{key} 必须是不小于 0 的数字（秒）")

        tools = d.get("tools")
        if not isinstance(tools, dict):
            raise ConfigError("tools 必须是对象，键为工具 ID")
        for tool_id, tool in tools.items():
            if str(tool_id).startswith("_"):
                continue
            if not isinstance(tool, dict):
                raise ConfigError(f"tools.{tool_id} 必须是对象")
            merged = {**TOOL_DEFAULTS, **tool}  # 用户只需填写要覆盖的键
            for key in ("launch_command", "launch_url"):
                if not isinstance(merged.get(key), str):
                    raise ConfigError(f"tools.{tool_id}.{key} 必须是字符串")
            if not _is_str_list(merged.get("launch_args")):
                raise ConfigError(f"tools.{tool_id}.launch_args 必须是字符串数组")
            if not isinstance(merged.get("enabled"), bool):
                raise ConfigError(f"tools.{tool_id}.enabled 必须是 true/false")
            expiry = merged.get("expiry_days")
            if expiry is not None and (isinstance(expiry, bool) or not isinstance(expiry, (int, float)) or expiry <= 0):
                raise ConfigError(f"tools.{tool_id}.expiry_days 必须是正数或 null")
            remind_hours = merged.get("expiry_remind_hours")
            if remind_hours is not None and (isinstance(remind_hours, bool) or not isinstance(remind_hours, (int, float)) or remind_hours <= 0):
                raise ConfigError(f"tools.{tool_id}.expiry_remind_hours 必须是正数或 null")
            if not isinstance(merged.get("ui_profile"), dict):
                raise ConfigError(f"tools.{tool_id}.ui_profile 必须是对象（相对窗口比例的坐标/阈值覆盖）")

        if not _is_str_list(d.get("adapter_modules")):
            raise ConfigError("adapter_modules 必须是字符串数组（可导入的模块名）")
        for key in ("data_file", "log_file"):
            if not isinstance(d.get(key), str):
                raise ConfigError(f"{key} 必须是字符串路径")

        custom = d.get("custom_adapters")
        if custom is not None:
            from .adapters.custom import CustomSpecError, validate_spec  # 延迟导入避免循环依赖

            if not isinstance(custom, dict):
                raise ConfigError("custom_adapters 必须是对象，键为工具 ID")
            for tool_id, spec in custom.items():
                if str(tool_id).startswith("_"):
                    continue
                try:
                    validate_spec(tool_id, spec)
                except CustomSpecError as exc:
                    raise ConfigError(str(exc)) from exc

        from .adapters import adapter_ids  # 延迟导入避免循环依赖

        known = set(adapter_ids()) | {key for key in (custom or {}) if not str(key).startswith("_")}
        for tool_id in tools:
            if not str(tool_id).startswith("_") and tool_id not in known:
                self.warnings.append(f"config.json 中的 tools.{tool_id} 没有对应的适配器，已被忽略")
        return self.warnings


def _is_str_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _validate_retry(value: Any, label: str) -> None:
    """重试策略片段：对象，键为 attempts / base_delay / max_delay / factor / jitter / budget，取值合法。"""
    if value is None:
        return
    if not isinstance(value, dict):
        raise ConfigError(f"{label} 必须是对象")
    unknown = sorted(set(value) - {"attempts", "base_delay", "max_delay", "factor", "jitter", "budget"})
    if unknown:
        raise ConfigError(f"{label} 含未知键：{', '.join(unknown)}")
    attempts = value.get("attempts", 3)
    if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1 or attempts > 20:
        raise ConfigError(f"{label}.attempts 必须是 1-20 的整数")
    for key in ("base_delay", "max_delay", "budget"):
        number = value.get(key, 0.5)
        if isinstance(number, bool) or not isinstance(number, (int, float)) or number < 0:
            raise ConfigError(f"{label}.{key} 必须是不小于 0 的数字")
    factor = value.get("factor", 2.0)
    if isinstance(factor, bool) or not isinstance(factor, (int, float)) or factor < 1:
        raise ConfigError(f"{label}.factor 必须是不小于 1 的数字")
    jitter = value.get("jitter", 0.25)
    if isinstance(jitter, bool) or not isinstance(jitter, (int, float)) or not 0 <= jitter < 1:
        raise ConfigError(f"{label}.jitter 必须在 [0, 1) 内")


def load_config(path: Any = None) -> Config:
    """读取并校验配置；文件不存在时返回默认配置（exists=False）。"""
    file_path = resolve_config_path(path)
    data = copy.deepcopy(DEFAULTS)
    exists = file_path.is_file()
    if exists:
        try:
            raw = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ConfigError(f"无法读取配置文件 {file_path}：{exc}") from exc
        if not isinstance(raw, dict):
            raise ConfigError(f"配置文件 {file_path} 的根节点必须是 JSON 对象")
        data = deep_merge(data, raw)
    config = Config(data, file_path, exists=exists)
    config.validate()
    return config
