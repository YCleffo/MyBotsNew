"""Tests for logging security: URL sanitization and sensitive field redaction."""

from __future__ import annotations

import subprocess
import sys
from textwrap import dedent

import httpx

from mybots.logging import redact_sensitive_data, sanitize_url


def test_sanitize_url_removes_query_params():
    raw = "https://example.com/watch?v=12345&secret_token=supersecret#section"
    sanitized = sanitize_url(raw)
    assert sanitized == "https://example.com/watch"
    assert "secret_token" not in sanitized
    assert "section" not in sanitized


def test_sanitize_url_removes_userinfo():
    raw = "https://user:password@example.com:8080/path/to/media"
    sanitized = sanitize_url(raw)
    assert sanitized == "https://example.com:8080/path/to/media"
    assert "user" not in sanitized
    assert "password" not in sanitized


def test_sanitize_url_invalid():
    assert sanitize_url("not a url") == "not a url"
    assert sanitize_url("") == ""


def test_bot_api_urls_and_nested_errors() -> None:
    token = "123456:synthetic_Marker-1"
    url = f"http://[::1]:8081/file/bot{token}/photos/p.jpg?signature=private"
    assert sanitize_url(url) == "http://[::1]:8081/file/bot[REDACTED]/photos/p.jpg"
    assert sanitize_url("/bot123456%3Asynthetic_Marker-1/getMe") == "/bot[REDACTED]/getMe"
    event = redact_sensitive_data(
        None,
        "error",
        {
            "error": f"GET {url} failed",
            "nested": [
                RuntimeError(token),
                {"request_url": url},
                httpx.URL(url),
                token.encode(),
                httpx.Request("GET", url),
                "/bot123456%253Asynthetic_Marker-1/getMe",
            ],
        },
    )
    assert "synthetic_Marker" not in str(event)
    assert "private" not in str(event)
    assert event["error"] == "GET http://[::1]:8081/file/bot[REDACTED]/photos/p.jpg failed"


def test_rendered_http_logs_and_tracebacks() -> None:
    # Exercise the actual process-wide setup without replacing pytest's capture handlers.
    script = dedent("""
        import logging
        import structlog
        from mybots.logging import configure_logging

        configure_logging("DEBUG")
        url = "http://user:private@telegram.local:8081/bot123456:synthetic_Marker/getMe?k=private"
        logging.getLogger("httpx").info("suppressed %s", url)
        logging.getLogger("httpx").warning("request %s", url)
        try:
            raise ValueError("failure at " + url)
        except ValueError:
            logging.getLogger("httpcore.connection").exception("retry %s", url)
            structlog.get_logger().exception("api_failure", error="POST " + url)
    """)
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, check=True, text=True
    )
    output = result.stdout + result.stderr
    assert "request http://telegram.local:8081/bot[REDACTED]/getMe" in output
    assert "retry " in output and "api_failure" in output and "ValueError" in output
    assert "synthetic_Marker" not in output and "private" not in output
    assert "suppressed" not in output


def test_redact_sensitive_data_processor():
    event_dict = {
        "event": "user_logged_in",
        "bot_token": "123456:ABC-DEF",
        "token": "secret_session_token",
        "authorization": "Bearer xyz123",
        "cookie": "session=abc",
        "init_data": "auth_date=123&hash=456",
        "hash": "abcdef0123456789",
        "nested": {
            "secret": "topsecret",
            "safe_key": "safe_value",
        },
        "safe_int": 42,
    }

    processed = redact_sensitive_data(None, "info", event_dict)

    assert processed["bot_token"] == "[REDACTED]"
    assert processed["token"] == "[REDACTED]"
    assert processed["authorization"] == "[REDACTED]"
    assert processed["cookie"] == "[REDACTED]"
    assert processed["init_data"] == "[REDACTED]"
    assert processed["hash"] == "[REDACTED]"
    assert processed["nested"]["secret"] == "[REDACTED]"
    assert processed["nested"]["safe_key"] == "safe_value"
    assert processed["safe_int"] == 42
