from __future__ import annotations

import logging
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, is_dataclass
from typing import Any
from urllib.parse import urlsplit

from loguru import logger
from pydantic import SecretStr


REDACTED = "[REDACTED]"

# Matched on the normalised key (lowercased, separators stripped), so
# "AppSecret", "app_secret" and "APP-SECRET" all collapse to one entry.
_SENSITIVE_KEYS = frozenset(
    {
        "accesstoken",
        "apikey",
        "appkey",
        "appsecret",
        "authorization",
        "cookie",
        "credential",
        "credentials",
        "databaseurl",
        "dsn",
        "jwt",
        "jwtsecret",
        "password",
        "passwordenc",
        "privatekey",
        "proxyauthorization",
        "pwd",
        "redisurl",
        "refreshtoken",
        "secret",
        "secretenc",
        "secretkey",
        "setcookie",
        "sign",
        "signature",
        "token",
        "webhookurl",
    }
)

# Suffix rules catch names the exact set cannot enumerate, such as
# "ems_password_enc" or "wecom_webhook_url".
_SENSITIVE_SUFFIXES = (
    "password",
    "passwordenc",
    "secret",
    "secretenc",
    "token",
    "apikey",
    "appkey",
    "credential",
    "privatekey",
    "webhookurl",
    "dsn",
)

_MAX_DEPTH = 8
_MAX_ITEMS = 200

_URL_QUERY_ALLOWLIST = frozenset({"page", "page_size", "limit", "offset"})


class RedactionError(ValueError):
    """A value cannot be rendered safely for logging."""


def normalize_key(key: object) -> str:
    text = key if isinstance(key, str) else str(key)
    return "".join(
        character
        for character in text.casefold()
        if character.isalnum()
    )


def is_sensitive_key(key: object) -> bool:
    normalized = normalize_key(key)
    if not normalized:
        return False
    if normalized in _SENSITIVE_KEYS:
        return True
    return any(
        normalized.endswith(suffix) for suffix in _SENSITIVE_SUFFIXES
    )


def redact_url(value: str) -> str:
    """Keep scheme, host and path; drop userinfo and unlisted query values.

    A DSN carries its credentials in userinfo, and a webhook URL carries its
    key in the query, so neither may be logged whole (issue #69).
    """
    try:
        parts = urlsplit(value)
    except ValueError:
        return REDACTED
    if not parts.scheme or not parts.netloc:
        return value
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    rendered = f"{parts.scheme}://{host}{parts.path}"
    if parts.query:
        kept = []
        for pair in parts.query.split("&"):
            name, separator, _raw = pair.partition("=")
            if not separator:
                continue
            if name.casefold() in _URL_QUERY_ALLOWLIST:
                kept.append(pair)
            else:
                kept.append(f"{name}={REDACTED}")
        if kept:
            rendered = f"{rendered}?{'&'.join(kept)}"
    return rendered


def redact(value: object, *, _depth: int = 0) -> Any:
    """Recursively strip credentials from a structure before it is logged."""
    if _depth > _MAX_DEPTH:
        return "[TRUNCATED]"
    if isinstance(value, SecretStr):
        # SecretStr exists precisely so the plaintext never leaves; a custom
        # serializer must not undo that.
        return REDACTED
    if isinstance(value, BaseException):
        return f"{type(value).__name__}: {redact(str(value), _depth=_depth)}"
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    if is_dataclass(value) and not isinstance(value, type):
        return redact(asdict(value), _depth=_depth)
    dumper = getattr(value, "model_dump", None)
    if callable(dumper):
        try:
            return redact(dumper(), _depth=_depth)
        except Exception:
            return f"<{type(value).__name__}>"
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= _MAX_ITEMS:
                result["..."] = "[TRUNCATED]"
                break
            name = key if isinstance(key, str) else str(key)
            result[name] = (
                REDACTED
                if is_sensitive_key(name)
                else redact(item, _depth=_depth + 1)
            )
        return result
    if isinstance(value, Sequence):
        items = [
            redact(item, _depth=_depth + 1)
            for item in list(value)[:_MAX_ITEMS]
        ]
        if len(value) > _MAX_ITEMS:
            items.append("[TRUNCATED]")
        return items
    if isinstance(value, (set, frozenset)):
        return sorted(
            (str(redact(item, _depth=_depth + 1)) for item in value),
        )[:_MAX_ITEMS]
    return f"<{type(value).__name__}>"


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
    r"(?i)([?&](?:token|access_token|jwt|key|secret|password|sign)=)"
    r"[^&\s\"']*"
)
# key=value pairs in a preformatted message, which structured redaction
# cannot reach because the value is already inside the string.
_SENSITIVE_ASSIGNMENT = re.compile(
    r"(?i)\b((?:[a-z0-9_]*"
    r"(?:password|secret|token|api_?key|app_?key|credential))\s*[=:]\s*)"
    r"(?!\[REDACTED\])[^\s,;)\"']+"
)
# Credentials embedded in a DSN or any other URL userinfo.
_URL_USERINFO = re.compile(
    r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@\"']+:[^/\s@\"']*@"
)
# Consumes the whole header value, not just the scheme word: "Bearer" alone
# is not the secret, the token after it is.
_AUTHORIZATION_HEADER = re.compile(
    r"(?i)\b(authorization\s*[=:]\s*)(?!\[REDACTED\])[^\n,;\"']+"
)


def _redact_text(message: str) -> str:
    redacted = _WEBSOCKET_QUERY.sub(
        r"\1?[REDACTED_QUERY]",
        message,
    )
    redacted = _URL_USERINFO.sub(
        rf"\1{REDACTED}@",
        redacted,
    )
    redacted = _AUTHORIZATION_HEADER.sub(
        rf"\1{REDACTED}",
        redacted,
    )
    redacted = _SENSITIVE_QUERY_VALUE.sub(
        r"\1[REDACTED]",
        redacted,
    )
    return _SENSITIVE_ASSIGNMENT.sub(
        rf"\1{REDACTED}",
        redacted,
    )


def _redact_log_message(message: str) -> str:
    return _redact_text(message)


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
