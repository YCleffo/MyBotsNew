"""Unit tests for secret redaction, cookie filesystem security, and archive hygiene."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from mybots.logging import redact_sensitive_data
from mybots.sources.access.material import CookieMaterialProvider
from mybots.sources.access.parser import validate_netscape_cookie_file

VALID_NETSCAPE = (
    "# Netscape HTTP Cookie File\n"
    ".example.com\tTRUE\t/\tTRUE\t2147483647\tsessionid\tsecret_cookie_val\n"
)


def test_logging_sanitizer_redacts_credentials_and_cookies() -> None:
    event_dict: dict[str, object] = {
        "event": "download_failed",
        "bot_token": "123456:ABC-DEF_secret_token",
        "sessionid": "super_secret_session_id_val",
        "csrftoken": "csrf_1234567890",
        "auth_token": "bearer_jwt_secret",
        "cookie": "sessionid=xyz; csrftoken=abc",
        "cookies": "raw_cookie_material_content",
        "authorization": "Bearer secret_bearer_token",
        "password": "my_db_password",
        "safe_key": "safe_public_value",
        "request_url": "https://api.example.com/v1/resource?token=secret123&user=42#frag",
    }

    sanitized = redact_sensitive_data(None, "test", event_dict)

    # All sensitive credential keys MUST be masked
    assert sanitized["bot_token"] == "[REDACTED]"
    assert sanitized["sessionid"] == "[REDACTED]"
    assert sanitized["csrftoken"] == "[REDACTED]"
    assert sanitized["auth_token"] == "[REDACTED]"
    assert sanitized["cookie"] == "[REDACTED]"
    assert sanitized["cookies"] == "[REDACTED]"
    assert sanitized["authorization"] == "[REDACTED]"
    assert sanitized["password"] == "[REDACTED]"

    # Safe keys remain intact
    assert sanitized["safe_key"] == "safe_public_value"

    # URL query string & fragments are stripped
    assert sanitized["request_url"] == "https://api.example.com/v1/resource"


def test_directory_traversal_cookie_path_rejected(tmp_path: Path) -> None:
    provider = CookieMaterialProvider(tmp_path)

    # Path traversal ../..
    with pytest.raises(ValueError, match="Path traversal"):
        provider.resolve_profile_path("youtube", "../../.env")

    # Absolute path escape
    with pytest.raises(ValueError, match="Path traversal"):
        provider.resolve_profile_path("youtube", "/etc/passwd")

    with pytest.raises(ValueError, match="Path traversal"):
        provider.resolve_profile_path("youtube", "C:\\Windows\\win.ini")


def test_symlink_cookie_escape_rejected(tmp_path: Path) -> None:
    source_dir = tmp_path / "youtube"
    source_dir.mkdir()
    target_secret = tmp_path / ".env"
    target_secret.write_text("POSTGRES_PASSWORD=secret", encoding="utf-8")

    link_path = source_dir / "account_link.txt"
    try:
        os.symlink(target_secret, link_path)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation not supported in current test environment")

    # validate_netscape_cookie_file MUST reject symlinks
    assert validate_netscape_cookie_file(link_path, max_bytes=10000) is False

    # resolve_profile_path MUST reject symlinks
    provider = CookieMaterialProvider(tmp_path)
    with pytest.raises(ValueError, match="Symlinks are forbidden"):
        provider.resolve_profile_path("youtube", "account_link.txt")


@pytest.mark.asyncio
async def test_temporary_cookie_copy_cleanup(tmp_path: Path) -> None:
    provider = CookieMaterialProvider(tmp_path)
    yt_dir = tmp_path / "youtube"
    yt_dir.mkdir()
    cookie_file = yt_dir / "acc.txt"
    cookie_file.write_text(VALID_NETSCAPE, encoding="utf-8")

    temp_path: Path | None = None
    async with provider.temporary_cookie_copy(cookie_file) as copy_file:
        temp_path = copy_file
        # Temporary copy exists during context
        assert temp_path.is_file()
        assert temp_path.read_text(encoding="utf-8") == VALID_NETSCAPE

    # Immediately after context exits, temporary copy is guaranteed deleted
    assert temp_path is not None
    assert not temp_path.exists()


def test_archive_and_docker_hygiene_ignores_cookies() -> None:
    gitignore = Path(".gitignore").read_text(encoding="utf-8")
    dockerignore = Path(".dockerignore").read_text(encoding="utf-8")

    # Both ignore files MUST exclude runtime/ and cookies
    assert "runtime" in gitignore
    assert "cookies" in gitignore
    assert "runtime" in dockerignore
    assert "cookies" in dockerignore
