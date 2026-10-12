"""Netscape HTTP Cookie format validation and parsing primitives."""

from __future__ import annotations

import os
import time
from http.cookiejar import LoadError, MozillaCookieJar
from pathlib import Path


def validate_netscape_cookie_file(path: Path, max_bytes: int = 256 * 1024) -> bool:
    """Validate that a file is a non-symlink, regular, bounded Netscape cookie file.

    Returns True if the file contains at least one syntactically valid cookie entry.
    Fails closed (returns False) on any error without exposing cookie material.
    """
    try:
        # Prevent symlinks and traversal
        if not path.is_file() or path.is_symlink():
            return False

        # Additional OS-level symlink check
        if os.path.islink(path):
            return False

        # Check bounds
        stat = path.stat()
        if stat.st_size == 0 or stat.st_size > max_bytes:
            return False

        jar = MozillaCookieJar(str(path))
        jar.load(ignore_discard=True, ignore_expires=True)
        return len(jar) > 0
    except (OSError, LoadError, UnicodeDecodeError, ValueError):
        return False


def is_usable_netscape_cookie_file(
    path: Path,
    max_bytes: int = 256 * 1024,
    current_time: float | None = None,
) -> bool:
    """Validate that a cookie file is syntactically valid AND has at least one active (non-expired) cookie.

    A file containing only expired cookies is syntactically valid, but NOT a usable credential.
    """
    try:
        if not validate_netscape_cookie_file(path, max_bytes=max_bytes):
            return False

        now_ts = current_time if current_time is not None else time.time()
        jar = MozillaCookieJar(str(path))
        jar.load(ignore_discard=True, ignore_expires=True)

        for cookie in jar:
            if cookie.expires is None:
                # Session cookie (no explicit expiration) is active
                return True
            if cookie.expires > now_ts:
                # Non-expired cookie
                return True

        return False
    except (OSError, LoadError, UnicodeDecodeError, ValueError):
        return False
