"""日志配置：文件轮转 + 敏感信息脱敏。"""
from __future__ import annotations

import logging
import re
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from utils.paths import log_dir

APP_LOGGER_NAME = "StockFloat"
_configured = False

_SECRET_PATTERN = re.compile(
    r"(?i)\b(token|api[_-]?key|secret|password)\b\s*[=:]\s*([^\s,;&]+)"
)


class _RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - 极端情况下不阻塞日志
            return True
        redacted = _SECRET_PATTERN.sub(lambda m: f"{m.group(1)}=***", message)
        record.msg = redacted
        record.args = ()
        return True


def setup_logging(
    level: str = "INFO",
    max_bytes: int = 5 * 1024 * 1024,
    backup_count: int = 3,
    log_path: Optional[Path] = None,
) -> logging.Logger:
    """初始化应用日志，幂等。"""
    global _configured
    logger = logging.getLogger(APP_LOGGER_NAME)
    if _configured:
        logger.setLevel(getattr(logging, str(level).upper(), logging.INFO))
        return logger

    logger.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    logger.propagate = False
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    redact = _RedactFilter()

    target = log_path or (log_dir() / "stockfloat.log")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            target, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        file_handler.addFilter(redact)
        logger.addHandler(file_handler)
    except OSError as exc:  # pragma: no cover - 磁盘不可写时退化为控制台
        print(f"[StockFloat] 无法创建日志文件: {exc}", file=sys.stderr)

    if not getattr(sys, "frozen", False) and sys.stderr is not None:
        console = logging.StreamHandler()
        console.setFormatter(formatter)
        console.addFilter(redact)
        logger.addHandler(console)

    _configured = True
    logger.info("日志系统已初始化: %s", target)
    return logger


def get_logger(name: str = APP_LOGGER_NAME) -> logging.Logger:
    """返回挂到应用日志器下的子日志器，确保写入同一文件并继承脱敏过滤器。"""
    if name == APP_LOGGER_NAME or name.startswith(f"{APP_LOGGER_NAME}."):
        return logging.getLogger(name)
    return logging.getLogger(f"{APP_LOGGER_NAME}.{name}")
