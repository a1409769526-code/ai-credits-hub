"""脱敏：日志、CLI ``--json`` 输出、通知 payload 统一经过这里。

原则：
- 只做“模式级”脱敏（邮箱 / 手机号 / 卡号样长数字 / 令牌与口令键值 / Bearer / JWT / 家目录路径），
  不改变其它文本；看板与日志仍然可读、可排查；
- 脱敏在**输出前**统一进行（日志 formatter、CLI JSON、通知 payload），存储里的原始记录不动；
- 不依赖第三方库。
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

REDACTED = "[已脱敏]"
EMAIL = "[邮箱]"
PHONE = "[手机号]"
LONG_NUMBER = "[长数字]"

_SECRET_KEYS = (
    "token", "access_token", "refresh_token", "id_token", "api_key", "apikey", "api-key", "secret", "client_secret",
    "password", "passwd", "pwd", "cookie", "set-cookie", "authorization", "session_id", "sessionid", "credential",
)

_RULES: list[tuple[re.Pattern[str], Any]] = [
    # Authorization: Bearer xxx / Basic xxx
    (re.compile(r"(?i)\b(bearer|basic)\s+([A-Za-z0-9\-._~+/=]{8,})"), lambda m: f"{m.group(1)} {REDACTED}"),
    # JWT
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), REDACTED),
    # 常见厂商密钥前缀
    (re.compile(r"\b(sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b"), REDACTED),
    # 键值形式的口令 / 令牌（key=value、key: value、"key": "value"）
    (
        re.compile(r"(?i)(\b(?:" + "|".join(re.escape(k) for k in _SECRET_KEYS) + r")\b['\"]?\s*[=:]\s*['\"]?)(?!\[已脱敏\])(?!(?:bearer|basic)\b)([^\s'\",;&}\[\]]{3,})"),  # “Authorization: Bearer xxx” 由上一条规则处理
        lambda m: f"{m.group(1)}{REDACTED}",
    ),
    (re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![\w.-])"), EMAIL),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), PHONE),
    (re.compile(r"(?<!\d)\d{16,19}(?!\d)"), LONG_NUMBER),
]


def _home_rules() -> list[tuple[re.Pattern[str], Any]]:
    """当前用户的真实家目录 → ~；以及通用 /home/<user>/、/Users/<user>/、/root/（保留前一个分隔符）。"""
    lead = r"(^|[\s\"'(=:])"

    def keep_lead(m: re.Match[str]) -> str:
        return f"{m.group(1)}~/" if m.group(0).endswith("/") else f"{m.group(1)}~"

    rules: list[tuple[re.Pattern[str], Any]] = []
    home = str(Path.home())
    if home and home not in ("/", ""):
        rules.append((re.compile(re.escape(home) + r"(?=/|$)"), "~"))
    rules.append((re.compile(lead + r"/home/[^/\s\"']+(?:/|$)"), keep_lead))
    rules.append((re.compile(lead + r"/Users/[^/\s\"']+(?:/|$)"), keep_lead))
    rules.append((re.compile(lead + r"/root(?:/|$)"), keep_lead))
    return rules


_HOME_RULES = _home_rules()


def redact(text: str | None) -> str:
    """按模式脱敏一段文本；None / 空串原样返回。"""
    if not text or not isinstance(text, str):
        return text or ""
    out = text
    for pattern, repl in _RULES:
        out = pattern.sub(repl, out)
    for pattern, repl in _HOME_RULES:
        out = pattern.sub(repl, out)
    return out


def redact_obj(value: Any) -> Any:
    """递归脱敏 dict / list 里的所有字符串（返回新对象，不修改入参）。"""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: redact_obj(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_obj(item) for item in value]
    return value


def looks_secret(value: str) -> bool:
    """配置向导用：判断一个值是否“像密钥”（不落明文日志 / 提示用户）。"""
    if not isinstance(value, str) or len(value) < 8:
        return False
    if any(pattern.search(value) for pattern, _ in _RULES[:4]):
        return True
    lowered = value.lower()
    return any(f"{key}=" in lowered or f"{key}:" in lowered for key in _SECRET_KEYS)


class RedactingFormatter(logging.Formatter):
    """日志 formatter：先照常格式化，再对整行脱敏（含异常堆栈文本）。"""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


__all__ = ["EMAIL", "LONG_NUMBER", "PHONE", "REDACTED", "RedactingFormatter", "looks_secret", "redact", "redact_obj"]
