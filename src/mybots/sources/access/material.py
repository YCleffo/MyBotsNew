"""Encapsulated material provider for secret cookie files and isolated temporary copies."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import stat
import tempfile
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path


def compute_profile_id(source_key: str, filename: str) -> str:
    """Derive a stable, opaque profile ID (≥128 bits: 32 hex chars) from source key and relative filename.

    Computed strictly from source key and filename, NOT from cookie content.
    """
    clean_key = source_key.strip().lower()
    clean_name = filename.strip()
    return hashlib.sha256(f"{clean_key}:{clean_name}".encode()).hexdigest()[:32]


def compute_material_revision(
    source_key: str, profile_id: str, file_size: int, mtime_ns: int
) -> str:
    """Derive an operational file revision token from file metadata, NEVER from cookie secret content."""
    payload = f"{source_key}:{profile_id}:{file_size}:{mtime_ns}".encode()
    return hashlib.sha256(payload).hexdigest()[:32]


class CookieMaterialProvider:
    """Resolves and isolates physical cookie files for source adapters.

    Guarantees operator secrets are read-only and never exposed to domain models or jobs.
    """

    def __init__(self, cookie_root: Path) -> None:
        self.cookie_root = cookie_root

    def source_dir(self, source_key: str) -> Path:
        """Resolve the directory for a source_key preventing path traversal."""
        clean_key = source_key.strip().lower()
        if not clean_key or ".." in clean_key or "/" in clean_key or "\\" in clean_key:
            raise ValueError(f"Invalid source key for cookie material: {source_key!r}")
        directory = self.cookie_root / clean_key
        if directory.is_symlink():
            raise ValueError("Symlink source directory rejected")
        target = directory.resolve()
        resolved_root = self.cookie_root.resolve()
        if not target.is_relative_to(resolved_root):
            raise ValueError(f"Path traversal detected in source key: {source_key!r}")
        return target

    def resolve_profile_path(self, source_key: str, filename: str) -> Path:
        """Safely resolve a filename within the source directory, preventing path traversal."""
        sdir = self.source_dir(source_key)
        clean_name = filename.strip()
        if not clean_name or ".." in clean_name or "/" in clean_name or "\\" in clean_name:
            raise ValueError(f"Path traversal or invalid filename rejected: {filename!r}")
        target = sdir / clean_name
        if target.is_symlink() or os.path.islink(target):
            raise ValueError("Symlinks are forbidden for cookie material")
        if not target.resolve().is_relative_to(sdir):
            raise ValueError(f"Path traversal detected: {filename!r}")

        # Check symlinks and reparse points
        if target.is_symlink() or os.path.islink(target):
            raise ValueError(f"Symlink rejected for cookie material: {filename!r}")

        return target

    @asynccontextmanager
    async def temporary_cookie_copy(
        self, original_path: Path, max_bytes: int = 256 * 1024
    ) -> AsyncGenerator[Path, None]:
        """Create an isolated, private per-operation temporary directory and copy.

        POSIX permissions:
        - temp directory: 0700
        - temp file: 0600
        The original file is treated as read-only operator secret material.
        Guaranteed deletion of both the file and private directory in the finally block.
        """
        # Create isolated per-operation temporary directory
        token = hashlib.sha256(os.urandom(32)).hexdigest()[:16]
        base_temp = Path(tempfile.gettempdir()) / "mybots_cookie_runs"
        await asyncio.to_thread(base_temp.mkdir, parents=True, exist_ok=True)

        op_dir = base_temp / f"run_{token}"

        def _create_isolated_copy() -> Path:
            # Safe TOCTOU checks immediately before opening
            if original_path.is_symlink() or os.path.islink(original_path):
                raise ValueError("Symlink cookie file rejected before copy")

            before = original_path.lstat()
            if not stat.S_ISREG(before.st_mode):
                raise ValueError("Cookie material must be a regular file")
            if before.st_size == 0 or before.st_size > max_bytes:
                raise ValueError(f"Cookie file size out of bounds ({before.st_size} bytes)")

            op_dir.mkdir(parents=True, exist_ok=True)
            if hasattr(os, "chmod"):
                try:
                    os.chmod(op_dir, 0o700)
                except OSError:
                    pass

            target_file = op_dir / f"cookie_{token}.txt"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            mode = 0o600
            fd = os.open(target_file, flags, mode)
            try:
                with os.fdopen(fd, "wb") as dst:
                    source_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                    source_fd = os.open(original_path, source_flags)
                    with os.fdopen(source_fd, "rb") as src:
                        opened = os.fstat(src.fileno())
                        if (
                            not stat.S_ISREG(opened.st_mode)
                            or opened.st_dev != before.st_dev
                            or opened.st_ino != before.st_ino
                            or opened.st_size != before.st_size
                        ):
                            raise ValueError("Cookie file changed while opening")
                        data = src.read(max_bytes + 1)
                        if len(data) != before.st_size:
                            raise ValueError("Cookie file changed while copying")
                        dst.write(data)
            except Exception:
                shutil.rmtree(op_dir, ignore_errors=True)
                raise
            return target_file

        temp_file = await asyncio.to_thread(_create_isolated_copy)
        try:
            yield temp_file
        finally:

            def _cleanup() -> None:
                try:
                    if temp_file.is_file():
                        temp_file.unlink(missing_ok=True)
                except OSError:
                    pass
                try:
                    if op_dir.is_dir():
                        shutil.rmtree(op_dir, ignore_errors=True)
                except OSError:
                    pass

            await asyncio.to_thread(_cleanup)
