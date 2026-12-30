"""Netscape HTTP Cookie format validation and parsing primitives."""

from __future__ import annotations

import time
from http.cookiejar import LoadError, MozillaCookieJar
from pathlib import Path


def cookie_expiration(path: Path, max_bytes: int) -> float | None:
    """Return the last cookie's expiry, infinity for a session, or None for invalid files."""
    try:
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= max_bytes:
            return None

        jar = MozillaCookieJar(str(path))
        jar.load(ignore_discard=True, ignore_expires=True)
        return max(
            (float("inf") if cookie.expires is None else float(cookie.expires) for cookie in jar),
            default=None,
        )
    except (OSError, LoadError, UnicodeDecodeError, ValueError, OverflowError):
        return None


def validate_netscape_cookie_file(path: Path, max_bytes: int = 256 * 1024) -> bool:
    """Validate syntax independently of whether the cookies have expired."""
    return cookie_expiration(path, max_bytes) is not None


def is_usable_netscape_cookie_file(
    path: Path,
    max_bytes: int = 256 * 1024,
    current_time: float | None = None,
) -> bool:
    """Validate that a cookie file is syntactically valid AND has at least one active (non-expired) cookie.

    A file containing only expired cookies is syntactically valid, but NOT a usable credential.
    """
    expires = cookie_expiration(path, max_bytes)
    return expires is not None and expires > (
        current_time if current_time is not None else time.time()
    )
