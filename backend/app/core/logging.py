from __future__ import annotations

import logging
import re
import sys
from typing import Any

from loguru import logger


class _InterceptHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame = logging.currentframe()
        depth = 0
        while frame and (
            depth == 0 or frame.f_code.co_filename == logging.__file__
        ):
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(
            level,
            _redact_log_message(record.getMessage()),
        )


_WEBSOCKET_QUERY = re.compile(
    r'(?i)(WebSocket\s+[^\s?"]+)\?[^"\s]+'
)
_SENSITIVE_QUERY_VALUE = re.compile(
    r"(?i)([?&](?:token|access_token|jwt|key)=)[^&\s\"']*"
)


def _redact_log_message(message: str) -> str:
    redacted = _WEBSOCKET_QUERY.sub(
        r"\1?[REDACTED_QUERY]",
        message,
    )
    return _SENSITIVE_QUERY_VALUE.sub(
        r"\1[REDACTED]",
        redacted,
    )


def configure_logging(service_name: str, *, sink: Any = sys.stdout) -> Any:
    logger.remove()
    logger.configure(extra={"service": service_name})
    logger.add(
        sink,
        serialize=True,
        backtrace=False,
        diagnose=False,
        enqueue=False,
    )

    intercept = _InterceptHandler()
    logging.basicConfig(
        handlers=[intercept],
        level=logging.INFO,
        force=True,
    )
    for logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        std_logger = logging.getLogger(logger_name)
        std_logger.handlers = [intercept]
        std_logger.propagate = False
    for logger_name in ("httpx", "httpcore"):
        logging.getLogger(logger_name).setLevel(logging.WARNING)

    return logger.bind()
