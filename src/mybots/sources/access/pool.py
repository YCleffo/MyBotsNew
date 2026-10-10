"""Source-neutral cookie pool and hot-reloading directory registry."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from mybots.sources.access.material import CookieMaterialProvider, compute_profile_id
from mybots.sources.access.models import AuthProfileRef
from mybots.sources.access.parser import validate_netscape_cookie_file

if TYPE_CHECKING:
    from mybots.config import SourceAuthSettings


@dataclass(slots=True)
class DiscoveredProfile:
    profile_id: str
    source_key: str
    file_path: Path
    mtime: float
    size_bytes: int
    is_valid: bool


class CookieProfileRegistry:
    """Discovers, validates, and manages source cookie files with bounded hot reload.

    Arbitrary source directories under cookie_root are supported.
    File names and extensions carry no business logic.
    """

    def __init__(
        self,
        cookie_root: Path,
        *,
        material_provider: CookieMaterialProvider | None = None,
        rescan_seconds: int = 30,
        max_profiles_per_source: int = 50,
        max_cookie_file_bytes: int = 256 * 1024,
        profile_max_concurrency: int = 1,
    ) -> None:
        self.cookie_root = cookie_root
        self.material = material_provider or CookieMaterialProvider(cookie_root)
        self.rescan_seconds = rescan_seconds
        self.max_profiles_per_source = max_profiles_per_source
        self.max_cookie_file_bytes = max_cookie_file_bytes
        self.profile_max_concurrency = profile_max_concurrency

        self._profiles: dict[
            str, dict[str, DiscoveredProfile]
        ] = {}  # source_key -> {profile_id: entry}
        self._last_scan: dict[str, float] = {}  # source_key -> timestamp
        self._semaphores: dict[str, asyncio.Semaphore] = {}  # profile_id -> Semaphore
        self._lock = asyncio.Lock()

    @classmethod
    def from_settings(
        cls,
        settings: SourceAuthSettings,
        material_provider: CookieMaterialProvider | None = None,
    ) -> CookieProfileRegistry:
        return cls(
            cookie_root=settings.cookie_root,
            material_provider=material_provider,
            rescan_seconds=settings.rescan_seconds,
            max_profiles_per_source=settings.max_profiles_per_source,
            max_cookie_file_bytes=settings.max_cookie_file_bytes,
            profile_max_concurrency=settings.profile_max_concurrency,
        )

    def _get_semaphore(self, profile_id: str) -> asyncio.Semaphore:
        if profile_id not in self._semaphores:
            self._semaphores[profile_id] = asyncio.Semaphore(self.profile_max_concurrency)
        return self._semaphores[profile_id]

    async def scan_source(self, source_key: str, *, force: bool = False) -> list[DiscoveredProfile]:
        """Scan or refresh cookie profiles for a given source key."""
        now = time.monotonic()
        if not force and source_key in self._last_scan:
            if now - self._last_scan[source_key] < self.rescan_seconds:
                return [p for p in self._profiles.get(source_key, {}).values() if p.is_valid]

        source_dir = self.material.source_dir(source_key)
        if not source_dir.is_dir():
            async with self._lock:
                self._profiles[source_key] = {}
                self._last_scan[source_key] = now
            return []

        def _read_dir() -> list[tuple[str, Path, float, int]]:
            found: list[tuple[str, Path, float, int]] = []
            try:
                # Direct children only, no recursion
                for entry in os.scandir(source_dir):
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    if os.path.islink(entry.path):
                        continue
                    path = Path(entry.path)
                    try:
                        stat = entry.stat(follow_symlinks=False)
                        found.append((entry.name, path, stat.st_mtime, stat.st_size))
                    except OSError:
                        continue
            except OSError:
                return []
            return found

        entries = await asyncio.to_thread(_read_dir)
        # Sort deterministically by filename
        entries.sort(key=lambda e: e[0])
        entries = entries[: self.max_profiles_per_source]

        new_profiles: dict[str, DiscoveredProfile] = {}
        for filename, path, mtime, size_bytes in entries:
            profile_id = compute_profile_id(source_key, filename)
            # Revalidate if new or modified
            existing = self._profiles.get(source_key, {}).get(profile_id)
            if (
                existing is not None
                and existing.mtime == mtime
                and existing.size_bytes == size_bytes
            ):
                new_profiles[profile_id] = existing
            else:
                is_valid = await asyncio.to_thread(
                    validate_netscape_cookie_file, path, self.max_cookie_file_bytes
                )
                new_profiles[profile_id] = DiscoveredProfile(
                    profile_id=profile_id,
                    source_key=source_key,
                    file_path=path,
                    mtime=mtime,
                    size_bytes=size_bytes,
                    is_valid=is_valid,
                )

        async with self._lock:
            self._profiles[source_key] = new_profiles
            self._last_scan[source_key] = now

        return [p for p in new_profiles.values() if p.is_valid]

    async def get_profiles_for_source(self, source_key: str) -> list[DiscoveredProfile]:
        """Convenience method returning currently active discovered profiles."""
        return await self.scan_source(source_key)

    async def get_profile_file(self, source_key: str, profile_id: str) -> Path | None:
        """Resolve an opaque profile ID to its valid physical file."""
        profiles = await self.scan_source(source_key)
        entry = next((p for p in profiles if p.profile_id == profile_id and p.is_valid), None)
        return entry.file_path if entry is not None else None

    @asynccontextmanager
    async def lease_profile(self, profile_ref: AuthProfileRef) -> AsyncGenerator[Path, None]:
        """Acquire a per-profile concurrency lease and produce an isolated temporary cookie copy.

        Does NOT hold any DB transaction during lease or copy lifetime.
        """
        sem = self._get_semaphore(profile_ref.profile_id)
        await sem.acquire()
        try:
            file_path = await self.get_profile_file(profile_ref.source_key, profile_ref.profile_id)
            if file_path is None:
                raise FileNotFoundError(f"Profile {profile_ref.profile_id} is no longer available")

            async with self.material.temporary_cookie_copy(file_path) as temp_copy:
                yield temp_copy
        finally:
            sem.release()
