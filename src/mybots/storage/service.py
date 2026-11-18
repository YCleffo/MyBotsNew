"""Filesystem storage with relative keys, streaming writes and atomic finalize."""

from __future__ import annotations

import hashlib
import os
import tempfile
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO


@dataclass(frozen=True, slots=True)
class StoredObject:
    storage_key: str
    size_bytes: int
    sha256: str


class StorageError(ValueError):
    pass


class StorageService:
    def __init__(self, root: Path, temp_root: Path | None = None) -> None:
        self.root = root.resolve()
        self.temp_root = (temp_root or root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.temp_root.mkdir(parents=True, exist_ok=True)

    def _path(self, storage_key: str) -> Path:
        key = PurePosixPath(storage_key)
        if not storage_key or key.is_absolute() or ".." in key.parts or "\\" in storage_key:
            raise StorageError("storage_key must be a non-empty relative POSIX path")
        path = (self.root / Path(*key.parts)).resolve()
        if self.root not in path.parents:
            raise StorageError("storage_key escapes storage root")
        return path

    def temporary_path(self, suffix: str = "") -> Path:
        fd, name = tempfile.mkstemp(prefix="mybots-", suffix=suffix, dir=self.temp_root)
        os.close(fd)
        return Path(name)

    def finalize(self, temporary_path: Path, storage_key: str) -> StoredObject:
        temporary_path = temporary_path.resolve()
        if self.temp_root not in temporary_path.parents:
            raise StorageError("temporary file is outside the temporary root")
        digest = hashlib.sha256()
        size = 0
        with temporary_path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
                size += len(chunk)
        self.publish(temporary_path, storage_key)
        return StoredObject(storage_key, size, digest.hexdigest())

    def publish(self, temporary_path: Path, storage_key: str) -> None:
        temporary_path = temporary_path.resolve()
        if self.temp_root not in temporary_path.parents:
            raise StorageError("temporary file is outside the temporary root")
        destination = self._path(storage_key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.replace(temporary_path, destination)

    def write_stream(self, chunks: BinaryIO, storage_key: str) -> StoredObject:
        temporary = self.temporary_path()
        try:
            with temporary.open("wb") as target:
                while chunk := chunks.read(1024 * 1024):
                    target.write(chunk)
            return self.finalize(temporary, storage_key)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    def open(self, storage_key: str) -> BinaryIO:
        return self._path(storage_key).open("rb")

    def resolve_path(self, storage_key: str) -> Path:
        """Return a validated local path for probing an already stored object."""
        return self._path(storage_key)

    async def write_async_stream(
        self, chunks: AsyncIterator[bytes], storage_key: str
    ) -> StoredObject:
        async with self.stage_async_stream(chunks) as (temporary, size, digest):
            self.publish(temporary, storage_key)
            return StoredObject(storage_key, size, digest)

    @asynccontextmanager
    async def stage_async_stream(
        self, chunks: AsyncIterator[bytes]
    ) -> AsyncGenerator[tuple[Path, int, str]]:
        temporary = self.temporary_path()
        digest = hashlib.sha256()
        size = 0
        try:
            with temporary.open("wb") as target:
                async for chunk in chunks:
                    digest.update(chunk)
                    size += len(chunk)
                    target.write(chunk)
            yield temporary, size, digest.hexdigest()
        finally:
            temporary.unlink(missing_ok=True)
