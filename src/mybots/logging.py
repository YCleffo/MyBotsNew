from __future__ import annotations

import logging
import re
import sys
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

import httpx
import structlog
from structlog.types import EventDict

_HTTP_URL = re.compile(r"""https?://[^\s<>"']+""", re.IGNORECASE)
# Local Bot API hosts use the same /bot<TOKEN>/ and /file/bot<TOKEN>/ paths.
_BOT_TOKEN = re.compile(r"(/bot|(?<!\w))\d{5,}(?::|%(?:25)*3a)[a-z0-9_-]{5,}", re.IGNORECASE)

REDACTED_KEYS = frozenset(
    {
        "token",
        "bot_token",
        "authorization",
        "cookie",
        "cookies",
        "set-cookie",
        "set_cookie",
        "api_hash",
        "password",
        "secret",
        "session",
        "sessionid",
        "csrftoken",
        "auth_token",
        "init_data",
        "initdata",
        "hash",
        "access_token",
        "refresh_token",
        "csrf_token",
    }
)


def _mask_telegram(text: str) -> str:
    return _BOT_TOKEN.sub(r"\1[REDACTED]", text)


def sanitize_url(url: str) -> str:
    """Strip user credentials, query string parameters, and fragments from URLs for safe logging."""
    if not url:
        return ""
    try:
        parts = urlsplit(_mask_telegram(url))
        if not parts.scheme and not parts.netloc:
            # Not a structured URL; don't risk leaking anything that might look like parameters
            return parts.path

        # Remove username:password from netloc
        netloc = parts.hostname or ""
        if ":" in netloc:
            netloc = f"[{netloc}]"
        if parts.port:
            netloc = f"{netloc}:{parts.port}"

        return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    except Exception:
        return "[sanitized_url]"


def sanitize_text(text: str) -> str:
    return _mask_telegram(_HTTP_URL.sub(lambda match: sanitize_url(match.group()), text))


class _SafeLogFilter(logging.Filter):
    """Sanitize interpolated messages and tracebacks before stdlib handlers emit them."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = sanitize_text(record.getMessage())
        record.args = ()
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = sanitize_text(record.exc_text)
        if record.stack_info:
            record.stack_info = sanitize_text(record.stack_info)
        return True


_LOG_FILTER = _SafeLogFilter()


def _redact_value(key: str, val: object) -> object:
    key_lower = key.lower().replace("-", "_")
    if key_lower in REDACTED_KEYS or any(
        key_lower.endswith(suffix) for suffix in ("_token", "_secret", "_password", "_hash")
    ):
        return "[REDACTED]"

    if isinstance(val, dict):
        d_val = cast(dict[object, object], val)
        return {str(k): _redact_value(str(k), v) for k, v in d_val.items()}
    if isinstance(val, (list, tuple)):
        items = cast(list[object] | tuple[object, ...], val)
        return [_redact_value(key, item) for item in items]
    if isinstance(val, httpx.URL):
        return sanitize_url(str(val))
    if isinstance(val, (bytes, bytearray)):
        return "[REDACTED]"
    if isinstance(val, str):
        return sanitize_url(val) if "url" in key_lower else sanitize_text(val)
    if isinstance(val, BaseException):
        return sanitize_text(str(val))

    if val is None or isinstance(val, (bool, int, float)):
        return val
    return sanitize_text(str(val))


def redact_sensitive_data(_logger: Any, _method_name: str, event_dict: EventDict) -> EventDict:
    """Structlog processor that masks secrets and sanitizes URLs in log event dicts."""
    for key, value in list(event_dict.items()):
        event_dict[key] = _redact_value(key, value)
    return event_dict


_event_level = logging.INFO


def set_event_level(level: int) -> None:
    global _event_level
    _event_level = (logging.ERROR, logging.WARNING, logging.INFO, logging.DEBUG)[level]


def _filter_events(_logger: Any, method: str, event: EventDict) -> EventDict:
    if getattr(logging, method.upper(), logging.INFO) < _event_level:
        raise structlog.DropEvent
    return event


def configure_logging(level: str) -> None:
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    global _event_level
    _event_level = numeric_level
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=numeric_level)
    for handler in logging.getLogger().handlers:
        handler.addFilter(_LOG_FILTER)
    # Bot API credentials are embedded in the request URL path.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            _filter_events,
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            redact_sensitive_data,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.DEBUG),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )
