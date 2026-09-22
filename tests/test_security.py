"""Security invariant tests.

Ensure that .env.example never contains real secret values and that
compose.yaml never injects TELEGRAM_API_ID/TELEGRAM_API_HASH into
the application container.
"""

from __future__ import annotations

import re
from pathlib import Path

# Real Telegram bot-token pattern: digits:alphanumeric 35+ chars
_BOT_TOKEN_RE = re.compile(r"\d{8,12}:AA[A-Za-z0-9_-]{33,}")

# Real API hash is a 32-character hex string
_API_HASH_RE = re.compile(r"[0-9a-f]{32}")

_PLACEHOLDER_PATTERNS = {
    "1234567890:AABB",
    "REPLACE_ME",
    "YOUR_API_ID",
    "your_api_hash_here",
}


def test_env_example_has_no_real_bot_token() -> None:
    example = Path(".env.example").read_text(encoding="utf-8")
    for line in example.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or not stripped.startswith("TELEGRAM_BOT_TOKEN"):
            continue
        value = stripped.split("=", 1)[1] if "=" in stripped else ""
        assert not _BOT_TOKEN_RE.fullmatch(value.strip()), (
            ".env.example contains what appears to be a real bot token. "
            "Replace it with a placeholder before committing."
        )


def test_env_example_has_no_real_api_hash() -> None:
    example = Path(".env.example").read_text(encoding="utf-8")
    for line in example.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or not stripped.startswith("TELEGRAM_API_HASH"):
            continue
        value = stripped.split("=", 1)[1].strip() if "=" in stripped else ""
        if _API_HASH_RE.fullmatch(value):
            is_placeholder = any(p.lower() in value.lower() for p in _PLACEHOLDER_PATTERNS)
            assert is_placeholder, (
                ".env.example contains a 32-hex-char TELEGRAM_API_HASH that looks real. "
                "Replace it with an obvious placeholder."
            )


def test_compose_yaml_does_not_expose_telegram_api_credentials_to_app() -> None:
    compose = Path("compose.yaml").read_text(encoding="utf-8")
    assert "TELEGRAM_API_ID" not in compose, (
        "compose.yaml must not inject TELEGRAM_API_ID into mybots-app."
    )
    assert "TELEGRAM_API_HASH" not in compose, (
        "compose.yaml must not inject TELEGRAM_API_HASH into mybots-app."
    )


def test_dockerfile_does_not_vendor_telegram_bot_api() -> None:
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    lower = dockerfile.lower()
    assert "telegram-bot-api.exe" not in lower, (
        "Dockerfile must not reference telegram-bot-api.exe — it is external."
    )
    for line in dockerfile.splitlines():
        ll = line.lower()
        if ("wget" in ll or "curl" in ll) and "telegram-bot-api" in ll:
            raise AssertionError(f"Dockerfile appears to download telegram-bot-api: {line.strip()}")
