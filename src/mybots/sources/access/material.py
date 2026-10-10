"""Encapsulated material provider for secret cookie files and isolated temporary copies."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import tempfile
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path


def compute_profile_id(source_key: str, filename: str) -> str:
    """Derive a stable, opaque profile ID from source key and relative filename.

    Computed strictly from source key and filename, NOT from cookie content.
    """
    clean_name = filename.strip()
    return hashlib.sha256(f"{source_key}:{clean_name}".encode()).hexdigest()[:16]


class CookieMaterialProvider:
    """Resolves and isolates physical cookie files for source adapters."""

    def __init__(self, cookie_root: Path) -> None:
        self.cookie_root = cookie_root

    def source_dir(self, source_key: str) -> Path:
        """Resolve the directory for a source_key preventing path traversal."""
        clean_key = source_key.strip()
        if not clean_key or ".." in clean_key or "/" in clean_key or "\\" in clean_key:
            raise ValueError("Invalid source key for cookie material")
        return self.cookie_root / clean_key

    def resolve_profile_path(self, source_key: str, filename: str) -> Path:
        """Safely resolve a filename within the source directory, preventing path traversal."""
        sdir = self.source_dir(source_key).resolve()
        clean_name = filename.strip()
        if not clean_name or ".." in clean_name or "/" in clean_name or "\\" in clean_name:
            raise ValueError(f"Path traversal or invalid filename rejected: {filename!r}")
        target = (sdir / clean_name).resolve()
        if not target.is_relative_to(sdir):
            raise ValueError(f"Path traversal detected: {filename!r}")
        return target

    @asynccontextmanager
    async def temporary_cookie_copy(self, original_path: Path) -> AsyncGenerator[Path, None]:
        """Create an isolated, bounded temporary copy of an operator cookie file.

        The original file is treated as read-only operator secret material.
        The temporary copy is deleted in the finally block.
        """
        temp_dir = Path(tempfile.gettempdir()) / "mybots_cookie_runs"
        await asyncio.to_thread(temp_dir.mkdir, parents=True, exist_ok=True)

        token = hashlib.sha256(os.urandom(32)).hexdigest()[:16]
        temp_file = temp_dir / f"tmp_cookie_{token}.txt"

        def _create_temp() -> None:
            # Restrictive file creation
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            mode = 0o600
            fd = os.open(temp_file, flags, mode)
            with os.fdopen(fd, "wb") as dst, original_path.open("rb") as src:
                shutil.copyfileobj(src, dst)

        await asyncio.to_thread(_create_temp)
        try:
            yield temp_file
        finally:

            def _cleanup() -> None:
                try:
                    if temp_file.is_file():
                        temp_file.unlink()
                except OSError:
                    pass

            await asyncio.to_thread(_cleanup)
