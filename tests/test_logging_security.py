"""Tests for logging security: URL sanitization and sensitive field redaction."""

from __future__ import annotations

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
