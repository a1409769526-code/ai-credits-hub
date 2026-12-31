"""日志：同时输出到终端与滚动日志文件（标准库 logging）。

所有日志行在输出前统一脱敏（邮箱 / 手机号 / 令牌与口令键值 / 家目录路径，见 ``app.redact``）：
OCR 摘要、窗口标题、请求行、异常堆栈里可能带出账号信息，日志文件与终端都不保留原文。
"""
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .redact import RedactingFormatter

LOGGER_NAME = "aich"
_FORMAT = "%(asctime)s %(levelname)-7s %(message)s"


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def setup_logging(
    log_file: Path | None = None,
    *,
    console_level: int | None = logging.INFO,
    file_level: int = logging.DEBUG,
) -> logging.Logger:
    """初始化全局日志。可重复调用（先清空旧 handler，便于 CLI 多次运行与测试）。"""
    logger = get_logger()
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    formatter = RedactingFormatter(_FORMAT, "%Y-%m-%d %H:%M:%S")
    if console_level is not None:
        console = logging.StreamHandler(sys.stderr)
        console.setLevel(console_level)
        console.setFormatter(formatter)
        logger.addHandler(console)
    if log_file is not None:
        try:
            Path(log_file).parent.mkdir(parents=True, exist_ok=True)
            file_handler = RotatingFileHandler(
                Path(log_file), maxBytes=1_000_000, backupCount=3, encoding="utf-8"
            )
            file_handler.setLevel(file_level)
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)
        except OSError as exc:  # 日志目录不可写不应阻止程序运行
            logger.warning("无法创建日志文件 %s：%s", log_file, exc)
    return logger
