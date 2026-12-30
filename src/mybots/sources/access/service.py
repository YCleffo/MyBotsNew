"""Orchestrator for anonymous-first source access, profile selection, and resilient fallback."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypeVar

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.sources.access.models import (
    AuthProfileHealth,
    AuthProfileRef,
    FailureScope,
    ProfileHealthState,
    SourceAccessFailure,
    SourceAccessFailureKind,
    SourceAuthPolicy,
)
from mybots.sources.access.planner import AuthAttemptPlanner
from mybots.sources.access.pool import CookieProfileRegistry, ProfileLeaseBusy
from mybots.sources.access.repository import AuthProfileRepository

T = TypeVar("T")


class SourceAccessService:
    """Orchestrates anonymous-first content acquisition and authenticated cookie rotation."""

    def __init__(
        self,
        registry: CookieProfileRegistry,
        repository: AuthProfileRepository,
        planner: AuthAttemptPlanner,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self.registry = registry
        self.repository = repository
        self.planner = planner
        self.sessions = session_factory

    async def record_source_rate_limit(self, source_key: str, seconds: float | None) -> float:
        # Explicit server delays take precedence over the locally generated backoff.
        default = min(self.planner.default_cooldown_seconds, self.planner.max_cooldown_seconds)
        duration = max(1.0, seconds or default)
        async with self.sessions.begin() as session:
            await self.repository.extend_source_cooldown(session, source_key, duration)
        return duration

    async def check_source_cooldown(self, source_key: str) -> None:
        async with self.sessions() as session:
            remaining = await self.repository.source_cooldown_remaining(session, source_key)
        if remaining > 0:
            raise SourceAccessFailure(
                SourceAccessFailureKind.RATE_LIMITED,
                "Source is cooling down",
                scope=FailureScope.SOURCE,
                retryable=True,
                cooldown_seconds=remaining,
            )

    async def execute_access(
        self,
        source_key: str,
        policy: SourceAuthPolicy,
        operation: Callable[[Path | None], Awaitable[T]],
        *,
        preferred_profile_id: str | None = None,
        persist_source_cooldown: bool = False,
    ) -> tuple[T, AuthProfileRef | None]:
        """Execute an operation using anonymous-first strategy and resilient profile rotation.

        1. ANONYMOUS ATTEMPT FIRST:
           If policy permits anonymous access, attempts operation(None).
           If successful, returns (result, None) without touching any cookie material.
        2. COOKIE POOL FALLBACK:
           If anonymous fails with a typed auth barrier (AUTH_REQUIRED, PRIVATE_OR_RESTRICTED),
           rotates through eligible profiles in the source cookie pool.
        """

        async def attempt(cookies: Path | None) -> T:
            if persist_source_cooldown:
                await self.check_source_cooldown(source_key)
            try:
                return await operation(cookies)
            except SourceAccessFailure as exc:
                if persist_source_cooldown and exc.kind in (
                    SourceAccessFailureKind.RATE_LIMITED,
                    SourceAccessFailureKind.TEMPORARY_BLOCK,
                    SourceAccessFailureKind.CHALLENGE_REQUIRED,
                ):
                    if exc.kind == SourceAccessFailureKind.CHALLENGE_REQUIRED:
                        exc.cooldown_seconds = max(
                            exc.cooldown_seconds or 0.0, self.planner.max_cooldown_seconds
                        )
                    exc.cooldown_seconds = await self.record_source_rate_limit(
                        source_key, exc.cooldown_seconds
                    )
                raise

        # Step 1: Anonymous attempt
        if policy in (
            SourceAuthPolicy.ANONYMOUS_ONLY,
            SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL,
        ):
            try:
                result = await attempt(None)
                return result, None
            except SourceAccessFailure as exc:
                should_rotate, _, _ = self.planner.classify_rotation_action(exc.kind, exc.scope)
                if policy == SourceAuthPolicy.ANONYMOUS_ONLY or not should_rotate:
                    raise

        # Step 2: Cookie pool
        discovered = await self.registry.scan_source(source_key)
        if not discovered:
            raise SourceAccessFailure(
                SourceAccessFailureKind.AUTH_REQUIRED,
                f"Authentication required for {source_key} but no cookie profiles are configured",
                scope=FailureScope.SOURCE,
                retryable=False,
            )

        async with self.sessions() as session:
            async with session.begin():
                health_map = await self.repository.get_health_map(session, source_key)

        attempted_profiles: set[str] = set()
        active_preferred = preferred_profile_id
        busy_profiles = 0

        while True:
            # Filter out profiles already attempted in this request
            unattempted = [p for p in discovered if p.profile_id not in attempted_profiles]
            profile_ref = self.planner.select_profile(
                source_key,
                unattempted,
                health_map,
                preferred_profile_id=active_preferred,
            )

            if profile_ref is None:
                if busy_profiles:
                    raise SourceAccessFailure(
                        SourceAccessFailureKind.RATE_LIMITED,
                        f"Cookie profiles for {source_key} are currently leased",
                        scope=FailureScope.SOURCE,
                        retryable=True,
                        cooldown_seconds=1.0,
                    )
                # Check if all eligible profiles are in temporary cooldown
                cooldowns = [
                    h.cooldown_until
                    for h in health_map.values()
                    if h.state
                    in (
                        ProfileHealthState.COOLDOWN,
                        ProfileHealthState.QUARANTINED,
                    )
                    and h.cooldown_until is not None
                ]
                if cooldowns and len(cooldowns) == len(discovered):
                    min_cooldown = min(cooldowns)
                    wait_seconds = max(1.0, (min_cooldown - datetime.now(UTC)).total_seconds())
                    raise SourceAccessFailure(
                        SourceAccessFailureKind.RATE_LIMITED,
                        f"All cookie profiles for {source_key} are currently cooling down",
                        scope=FailureScope.SOURCE,
                        retryable=True,
                        cooldown_seconds=wait_seconds,
                    )
                raise SourceAccessFailure(
                    SourceAccessFailureKind.AUTH_EXPIRED,
                    f"All cookie profiles for {source_key} are exhausted or invalid",
                    scope=FailureScope.SOURCE,
                    retryable=False,
                )

            attempted_profiles.add(profile_ref.profile_id)
            active_preferred = None  # only use affinity on first pool attempt
            health = health_map.get(profile_ref.profile_id)
            revision = health.material_revision if health else None

            try:
                async with self.registry.lease_profile(profile_ref) as temp_copy:
                    result = await attempt(temp_copy)

                async with self.sessions() as session:
                    async with session.begin():
                        await self.repository.record_success(
                            session, source_key, profile_ref.profile_id, expected_revision=revision
                        )
                return result, profile_ref

            except ProfileLeaseBusy:
                busy_profiles += 1
                continue
            except FileNotFoundError:
                # Another process owns this profile, or it disappeared after
                # discovery. Try the remaining eligible profiles.
                continue
            except SourceAccessFailure as exc:
                should_rotate, is_quarantine, is_invalid = self.planner.classify_rotation_action(
                    exc.kind, exc.scope
                )

                # A content, transport, or source-wide failure does not implicate
                # the selected credential and must not change its health.
                is_limited = exc.scope == FailureScope.PROFILE and exc.kind in (
                    SourceAccessFailureKind.RATE_LIMITED,
                    SourceAccessFailureKind.TEMPORARY_BLOCK,
                )
                if not (should_rotate or is_quarantine or is_limited):
                    raise

                consecutive = (health.consecutive_failures + 1) if health else 1
                cooldown_seconds = max(
                    self.planner.calculate_cooldown(consecutive, is_challenge=is_quarantine),
                    exc.cooldown_seconds or 0.0,
                )

                async with self.sessions() as session:
                    async with session.begin():
                        await self.repository.record_failure(
                            session,
                            source_key,
                            profile_ref.profile_id,
                            exc.kind,
                            cooldown_seconds,
                            quarantine=is_quarantine,
                            invalid=is_invalid,
                            expected_revision=revision,
                        )

                if not should_rotate:
                    exc.cooldown_seconds = cooldown_seconds
                    raise

                # Update in-memory health map for subsequent loop iterations
                now_utc = datetime.now(UTC)
                new_state = (
                    ProfileHealthState.INVALID
                    if is_invalid
                    else (
                        ProfileHealthState.QUARANTINED
                        if is_quarantine
                        else ProfileHealthState.COOLDOWN
                    )
                )
                health_map[profile_ref.profile_id] = AuthProfileHealth(
                    source_key=source_key,
                    profile_id=profile_ref.profile_id,
                    state=new_state,
                    consecutive_failures=consecutive,
                    last_failure_at=now_utc,
                    last_failure_code=exc.kind.value,
                    cooldown_until=(
                        None if is_invalid else now_utc + timedelta(seconds=cooldown_seconds)
                    ),
                    last_seen_at=now_utc,
                )
