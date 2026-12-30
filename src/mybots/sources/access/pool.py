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
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.sources.access.material import (
    CookieMaterialProvider,
    compute_material_revision,
    compute_profile_id,
)
from mybots.sources.access.models import AuthProfileRef
from mybots.sources.access.parser import cookie_expiration, is_usable_netscape_cookie_file

if TYPE_CHECKING:
    from mybots.config import SourceAuthSettings
    from mybots.sources.access.repository import AuthProfileRepository


@dataclass(slots=True)
class DiscoveredProfile:
    profile_id: str
    source_key: str
    file_path: Path
    mtime_ns: int
    size_bytes: int
    material_revision: str
    expires_at: float | None

    @property
    def is_valid(self) -> bool:
        return self.expires_at is not None

    @property
    def is_usable(self) -> bool:
        # A file can expire between scans without any metadata change.
        return self.expires_at is not None and self.expires_at > time.time()


class ProfileLeaseBusy(RuntimeError):
    """Another worker holds this profile's durable lease."""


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
        profile_lease_seconds: int = 60,
        repository: AuthProfileRepository | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self.cookie_root = cookie_root
        self.material = material_provider or CookieMaterialProvider(cookie_root)
        self.rescan_seconds = rescan_seconds
        self.max_profiles_per_source = max_profiles_per_source
        self.max_cookie_file_bytes = max_cookie_file_bytes
        self.profile_max_concurrency = profile_max_concurrency
        self.profile_lease_seconds = profile_lease_seconds
        self._repository = repository
        self._session_factory = session_factory

        self._profiles: dict[str, dict[str, DiscoveredProfile]] = {}
        self._last_scan: dict[str, float] = {}
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._lock = asyncio.Lock()

    @classmethod
    def from_settings(
        cls,
        settings: SourceAuthSettings,
        material_provider: CookieMaterialProvider | None = None,
        *,
        repository: AuthProfileRepository | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> CookieProfileRegistry:
        return cls(
            cookie_root=settings.cookie_root,
            material_provider=material_provider,
            rescan_seconds=settings.rescan_seconds,
            max_profiles_per_source=settings.max_profiles_per_source,
            max_cookie_file_bytes=settings.max_cookie_file_bytes,
            profile_max_concurrency=settings.profile_max_concurrency,
            profile_lease_seconds=settings.profile_lease_seconds,
            repository=repository,
            session_factory=session_factory,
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
                return [p for p in self._profiles.get(source_key, {}).values() if p.is_usable]

        source_dir = self.material.source_dir(source_key)
        if not source_dir.is_dir():
            async with self._lock:
                self._profiles[source_key] = {}
                self._last_scan[source_key] = now
            return []

        def _read_dir() -> list[tuple[str, Path, int, int]]:
            found: list[tuple[str, Path, int, int]] = []
            try:
                for entry in os.scandir(source_dir):
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    if os.path.islink(entry.path):
                        continue
                    path = Path(entry.path)
                    try:
                        stat = entry.stat(follow_symlinks=False)
                        found.append((entry.name, path, stat.st_mtime_ns, stat.st_size))
                    except OSError:
                        continue
            except OSError:
                return []
            return found

        entries = await asyncio.to_thread(_read_dir)
        entries.sort(key=lambda e: e[0])
        entries = entries[: self.max_profiles_per_source]

        revision_profiles: list[DiscoveredProfile] = []
        new_profiles: dict[str, DiscoveredProfile] = {}

        for filename, path, mtime_ns, size_bytes in entries:
            profile_id = compute_profile_id(source_key, filename)
            revision = compute_material_revision(source_key, profile_id, size_bytes, mtime_ns)
            existing = self._profiles.get(source_key, {}).get(profile_id)

            if (
                existing is not None
                and existing.mtime_ns == mtime_ns
                and existing.size_bytes == size_bytes
            ):
                new_profiles[profile_id] = existing
            else:
                expires = await asyncio.to_thread(
                    cookie_expiration, path, self.max_cookie_file_bytes
                )
                discovered = DiscoveredProfile(
                    profile_id=profile_id,
                    source_key=source_key,
                    file_path=path,
                    mtime_ns=mtime_ns,
                    size_bytes=size_bytes,
                    material_revision=revision,
                    expires_at=expires,
                )
                new_profiles[profile_id] = discovered
                # Compare against the durable revision even on process restart.
                revision_profiles.append(discovered)

        if revision_profiles and self._repository is not None and self._session_factory is not None:
            async with self._session_factory() as session:
                async with session.begin():
                    for prof in revision_profiles:
                        await self._repository.reset_modified_profile(
                            session,
                            prof.source_key,
                            prof.profile_id,
                            material_revision=prof.material_revision,
                        )

        async with self._lock:
            self._profiles[source_key] = new_profiles
            self._last_scan[source_key] = now

        return [p for p in new_profiles.values() if p.is_usable]

    async def get_profiles_for_source(self, source_key: str) -> list[DiscoveredProfile]:
        """Convenience method returning currently active discovered profiles."""
        return await self.scan_source(source_key)

    async def get_profile_file(self, source_key: str, profile_id: str) -> Path | None:
        """Resolve an opaque profile ID to its valid physical file."""
        profiles = await self.scan_source(source_key)
        entry = next((p for p in profiles if p.profile_id == profile_id and p.is_usable), None)
        return entry.file_path if entry is not None else None

    @asynccontextmanager
    async def lease_profile(
        self, profile_ref: AuthProfileRef, *, owner: str = "worker"
    ) -> AsyncGenerator[Path, None]:
        """Acquire a per-profile lease and produce an isolated temporary cookie copy.

        Uses distributed DB lease when session_factory and repository are present;
        also holds the process-local concurrency semaphore.
        Network operations are run OUTSIDE the database transaction.
        """
        sem = self._get_semaphore(profile_ref.profile_id)
        await sem.acquire()
        lease_token: UUID | None = None
        heartbeat: asyncio.Task[None] | None = None
        owner_task = asyncio.current_task()
        lease_lost = False
        try:
            # Distributed lease claim
            if self._repository is not None and self._session_factory is not None:
                async with self._session_factory() as session:
                    async with session.begin():
                        lease_token = await self._repository.acquire_lease(
                            session,
                            profile_ref.source_key,
                            profile_ref.profile_id,
                            owner=owner,
                            lease_seconds=self.profile_lease_seconds,
                        )
                if lease_token is None:
                    raise ProfileLeaseBusy(
                        f"Profile {profile_ref.profile_id} is currently leased by another active worker"
                    )
                sessions = self._session_factory
                repository = self._repository
                token = lease_token

                async def renew_until_released() -> None:
                    nonlocal lease_lost
                    while True:
                        await asyncio.sleep(max(1, self.profile_lease_seconds / 3))
                        try:
                            async with sessions() as session:
                                async with session.begin():
                                    renewed = await repository.renew_lease(
                                        session,
                                        profile_ref.source_key,
                                        profile_ref.profile_id,
                                        token,
                                        self.profile_lease_seconds,
                                    )
                            if not renewed:
                                raise ProfileLeaseBusy("Profile lease was lost")
                        except Exception:
                            lease_lost = True
                            if owner_task is not None:
                                owner_task.cancel()
                            return

                heartbeat = asyncio.create_task(renew_until_released())

            file_path = await self.get_profile_file(profile_ref.source_key, profile_ref.profile_id)
            if file_path is None:
                raise FileNotFoundError(f"Profile {profile_ref.profile_id} is no longer available")

            async with self.material.temporary_cookie_copy(
                file_path, max_bytes=self.max_cookie_file_bytes
            ) as temp_copy:
                # An operator can replace a cached file before the next scheduled scan.
                if not await asyncio.to_thread(
                    is_usable_netscape_cookie_file, temp_copy, self.max_cookie_file_bytes
                ):
                    raise FileNotFoundError("Cookie profile is no longer usable")
                try:
                    yield temp_copy
                    if lease_lost:
                        raise ProfileLeaseBusy("Profile lease was lost during operation")
                except asyncio.CancelledError:
                    if lease_lost:
                        raise ProfileLeaseBusy("Profile lease was lost during operation") from None
                    raise
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            if (
                lease_token is not None
                and self._repository is not None
                and self._session_factory is not None
            ):
                try:
                    async with self._session_factory() as session:
                        async with session.begin():
                            await self._repository.release_lease(
                                session,
                                profile_ref.source_key,
                                profile_ref.profile_id,
                                lease_token,
                            )
                except Exception:
                    pass
            sem.release()
