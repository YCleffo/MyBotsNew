from __future__ import annotations

import logging
import sys
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

import structlog
from structlog.types import EventDict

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


def sanitize_url(url: str) -> str:
    """Strip user credentials, query string parameters, and fragments from URLs for safe logging."""
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        if not parts.scheme and not parts.netloc:
            # Not a structured URL; don't risk leaking anything that might look like parameters
            return url.split("?")[0].split("#")[0]

        # Remove username:password from netloc
        netloc = parts.hostname or ""
        if parts.port:
            netloc = f"{netloc}:{parts.port}"

        return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    except Exception:
        return "[sanitized_url]"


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
    if isinstance(val, str) and ("url" in key_lower or val.startswith(("http://", "https://"))):
        return sanitize_url(val)

    return val


def redact_sensitive_data(_logger: Any, _method_name: str, event_dict: EventDict) -> EventDict:
    """Structlog processor that masks secrets and sanitizes URLs in log event dicts."""
    for key, value in list(event_dict.items()):
        event_dict[key] = _redact_value(key, value)
    return event_dict


def configure_logging(level: str) -> None:
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=numeric_level)
    # Bot API credentials are embedded in the request URL path.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            redact_sensitive_data,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )
