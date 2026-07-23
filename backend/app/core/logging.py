from __future__ import annotations

import logging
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
            record.getMessage(),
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

    return logger.bind()
