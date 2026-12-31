"""通知投递：以参数列表（不经 shell）执行用户配置的命令。

- 文本占位符（``{tool}`` ``{name}`` ``{message}`` 等）替换进参数时会先脱敏；
- ``payload``（可选）以 JSON 写入子进程 stdin，同样递归脱敏——通知里只会出现工具 ID、状态、
  稳定错误码与脱敏后的说明，不含截图路径 / OCR 文本 / 账号信息；
- 有限重试：非零退出、超时、可执行文件存在但无法启动时按 ``RetryPolicy`` 退避 + 抖动重试；
  可执行文件不存在属于配置问题，不重试；
- ``runner`` / ``sleep`` 可注入，离线测试不启动任何真实进程。
"""
from __future__ import annotations

import shlex
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .redact import redact, redact_obj
from .reliability import RetryPolicy

DEFAULT_TIMEOUT = 10.0
DEFAULT_POLICY = RetryPolicy(attempts=2, base_delay=0.5, max_delay=2.0, jitter=0.5)


@dataclass
class NotifyResult:
    ok: bool = False
    attempts: int = 0
    returncode: int | None = None
    error: str | None = None
    not_found: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "attempts": self.attempts, "returncode": self.returncode, "error": self.error, "not_found": self.not_found}


class NotifyConfigError(ValueError):
    """通知命令配置无法解析（引号不配对等）。"""


def build_argv(spec: Any, replace: dict[str, str] | None = None) -> list[str]:
    """把字符串（shlex 切分，不经 shell 执行）或列表变成参数列表，并替换脱敏后的占位符。"""
    try:
        argv = shlex.split(spec) if isinstance(spec, str) else [str(x) for x in spec]
    except ValueError as exc:
        raise NotifyConfigError(f"通知命令解析失败：{exc}") from exc
    safe_replace = {key: redact(value) for key, value in (replace or {}).items()}
    out = []
    for arg in argv:
        for key, value in safe_replace.items():
            arg = arg.replace(key, value)
        out.append(redact(arg) if not safe_replace else arg)
    return out


def run_notify(
    argv: list[str],
    *,
    payload: dict[str, Any] | None = None,
    policy: RetryPolicy = DEFAULT_POLICY,
    timeout: float = DEFAULT_TIMEOUT,
    runner: Callable[..., Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> NotifyResult:
    """执行通知命令；返回 ``NotifyResult``（不抛异常，由调用方决定如何记录）。"""
    if not argv:
        return NotifyResult(error="通知命令为空")
    import json

    runner = runner or subprocess.run

    stdin = json.dumps(redact_obj(payload), ensure_ascii=False, default=str) if payload is not None else ""
    result = NotifyResult()
    attempt = 0
    while True:
        attempt += 1
        result.attempts = attempt
        try:
            proc = runner(
                argv,
                input=stdin if payload is not None else None,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            result.error, result.not_found = f"通知命令不存在：{exc}", True  # 配置问题：不重试
            return result
        except subprocess.TimeoutExpired:
            result.error = f"通知命令超时（{timeout:g}s）"
        except (OSError, subprocess.SubprocessError) as exc:
            result.error = f"通知命令执行失败：{exc}"
        else:
            result.returncode = proc.returncode
            if proc.returncode == 0:
                result.ok, result.error = True, None
                return result
            result.error = f"通知命令退出码 {proc.returncode}"
        if attempt >= policy.attempts:
            return result
        sleep(min(backoff(policy, attempt), timeout))


def backoff(policy: RetryPolicy, attempt: int) -> float:
    from .reliability import backoff_delay

    return backoff_delay(policy, attempt)


__all__ = ["DEFAULT_POLICY", "DEFAULT_TIMEOUT", "NotifyConfigError", "NotifyResult", "build_argv", "run_notify"]
