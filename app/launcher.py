"""一键打开客户端：只使用 config.json 中用户配置的命令，不依赖任何第三方库。

安全约束：
- 命令以参数列表形式、不经 shell 执行（``subprocess.Popen(shell=False)``）；
- 未配置命令时返回 ``not_configured`` 结果并给出配置提示，不抛异常、不崩溃；
- 启动失败同样以结果对象返回，由看板/CLI 展示给用户。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass, field
from typing import Any

KIND_LAUNCHED = "launched"
KIND_OPENED_URL = "opened_url"
KIND_NOT_CONFIGURED = "not_configured"
KIND_LAUNCH_FAILED = "launch_failed"
KIND_DISABLED = "disabled"

_PLATFORM = {"darwin": "darwin", "win32": "win32"}.get(sys.platform, "linux")

# 已拉起的子进程：保留引用并由后台线程回收，避免 Popen 被回收时子进程仍在运行产生告警
_CHILDREN: list[subprocess.Popen] = []
_CHILDREN_LOCK = threading.Lock()
_REAPER: threading.Thread | None = None


@dataclass
class LaunchOutcome:
    ok: bool
    kind: str
    message: str
    command: list[str] = field(default_factory=list)
    pid: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "kind": self.kind,
            "message": self.message,
            "command": list(self.command),
            "pid": self.pid,
        }


def platform_key() -> str:
    return _PLATFORM


def not_configured_message(adapter: Any) -> str:
    hints = getattr(adapter, "launch_hints", None) or {}
    example = hints.get(_PLATFORM) or hints.get("darwin") or ""
    message = (
        f"尚未配置 {adapter.name} 的启动命令。请在 config.json 的 tools.\"{adapter.id}\" 中填写 "
        f"launch_command（可选 launch_args / launch_url），保存后刷新看板即可一键打开。"
    )
    if example:
        message += f" {_PLATFORM} 平台示例：{example}"
    return message


def _looks_like_path(command: str) -> bool:
    return bool(
        os.sep in command
        or (os.altsep and os.altsep in command)
        or command.startswith(".")
        or (os.name == "nt" and ":" in command)
    )


def _spawn(argv: list[str]) -> subprocess.Popen:
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(argv, **kwargs)


def _track(proc: subprocess.Popen) -> subprocess.Popen:
    global _REAPER
    with _CHILDREN_LOCK:
        _CHILDREN.append(proc)
        if _REAPER is None:
            _REAPER = threading.Thread(target=_reap, name="aich-launch-reaper", daemon=True)
            _REAPER.start()
    return proc


def _reap() -> None:
    while True:
        time.sleep(2)
        with _CHILDREN_LOCK:
            for proc in list(_CHILDREN):
                if proc.poll() is not None:  # 已退出：回收僵尸进程并释放引用
                    _CHILDREN.remove(proc)


def launch_tool(adapter: Any, tool_config: dict[str, Any] | None = None) -> LaunchOutcome:
    """按配置打开客户端或领取页面。任何失败都以 LaunchOutcome 返回，不抛异常。"""
    cfg = tool_config or {}
    if not cfg.get("enabled", True):
        return LaunchOutcome(False, KIND_DISABLED, f"{adapter.name} 已在 config.json 中停用（enabled=false）。")

    url = str(cfg.get("launch_url") or "").strip()
    command = str(cfg.get("launch_command") or "").strip()
    args = [str(a) for a in (cfg.get("launch_args") or [])]

    if url:
        if not url.lower().startswith(("http://", "https://")):
            return LaunchOutcome(False, KIND_LAUNCH_FAILED, f"launch_url 仅支持 http(s) 链接：{url}", [url])
        try:
            opened = webbrowser.open(url, new=2)
        except Exception as exc:  # 浏览器调用在不同平台差异很大，失败只提示
            return LaunchOutcome(False, KIND_LAUNCH_FAILED, f"打开链接失败：{exc}", [url])
        if opened:
            return LaunchOutcome(True, KIND_OPENED_URL, f"已在浏览器打开：{url}", [url])
        return LaunchOutcome(False, KIND_LAUNCH_FAILED, f"未找到可用浏览器，无法打开：{url}", [url])

    if not command:
        return LaunchOutcome(False, KIND_NOT_CONFIGURED, not_configured_message(adapter))

    argv = [command, *args]
    if not _looks_like_path(command) and shutil.which(command) is None:
        return LaunchOutcome(
            False,
            KIND_LAUNCH_FAILED,
            f"找不到可执行命令 {command!r}，请检查 config.json 中 tools.\"{adapter.id}\".launch_command 的路径。",
            argv,
        )
    try:
        proc = _track(_spawn(argv))
    except OSError as exc:
        return LaunchOutcome(False, KIND_LAUNCH_FAILED, f"启动失败：{exc}", argv)
    return LaunchOutcome(True, KIND_LAUNCHED, f"已启动 {adapter.name}：{' '.join(argv)}", argv, proc.pid)
