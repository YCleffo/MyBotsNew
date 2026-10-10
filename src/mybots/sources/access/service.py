"""Orchestrator for anonymous-first source access, profile selection, and resilient fallback."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TypeVar

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.sources.access.models import (
    AuthProfileRef,
    ProfileHealthState,
    SourceAccessFailure,
    SourceAccessFailureKind,
    SourceAuthPolicy,
)
from mybots.sources.access.planner import AuthAttemptPlanner
from mybots.sources.access.pool import CookieProfileRegistry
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

    async def execute_access(
        self,
        source_key: str,
        policy: SourceAuthPolicy,
        operation: Callable[[Path | None], Awaitable[T]],
        *,
        preferred_profile_id: str | None = None,
    ) -> tuple[T, AuthProfileRef | None]:
        """Execute an operation using anonymous-first strategy and resilient profile rotation.

        1. ANONYMOUS ATTEMPT FIRST:
           If policy permits anonymous access, attempts operation(None).
           If successful, returns (result, None) without touching any cookie material.
        2. COOKIE POOL FALLBACK:
           If anonymous fails with a typed auth barrier (AUTH_REQUIRED, PRIVATE_OR_RESTRICTED),
           rotates through eligible profiles in the source cookie pool.
        """
        # Step 1: Anonymous attempt
        if policy in (
            SourceAuthPolicy.ANONYMOUS_ONLY,
            SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL,
        ):
            try:
                result = await operation(None)
                return result, None
            except SourceAccessFailure as exc:
                should_rotate, _, _ = self.planner.classify_rotation_action(exc.kind)
                if policy == SourceAuthPolicy.ANONYMOUS_ONLY or not should_rotate:
                    raise

        # Step 2: Cookie pool
        discovered = await self.registry.scan_source(source_key)
        if not discovered:
            raise SourceAccessFailure(
                SourceAccessFailureKind.AUTH_REQUIRED,
                f"Authentication required for {source_key} but no cookie profiles are configured",
                retryable=False,
            )

        async with self.sessions() as session:
            async with session.begin():
                health_map = await self.repository.get_health_map(session, source_key)

        attempted_profiles: set[str] = set()
        active_preferred = preferred_profile_id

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
                # Check if all eligible profiles are in temporary cooldown
                cooldowns = [
                    h.cooldown_until
                    for h in health_map.values()
                    if h.state == ProfileHealthState.COOLDOWN and h.cooldown_until is not None
                ]
                if cooldowns and len(cooldowns) == len(discovered):
                    min_cooldown = min(cooldowns)
                    from datetime import UTC, datetime

                    wait_seconds = max(1.0, (min_cooldown - datetime.now(UTC)).total_seconds())
                    raise SourceAccessFailure(
                        SourceAccessFailureKind.RATE_LIMITED,
                        f"All cookie profiles for {source_key} are currently cooling down",
                        retryable=True,
                        cooldown_seconds=wait_seconds,
                    )
                raise SourceAccessFailure(
                    SourceAccessFailureKind.AUTH_EXPIRED,
                    f"All cookie profiles for {source_key} are exhausted or invalid",
                    retryable=False,
                )

            attempted_profiles.add(profile_ref.profile_id)
            active_preferred = None  # only use affinity on first pool attempt

            try:
                async with self.registry.lease_profile(profile_ref) as temp_copy:
                    result = await operation(temp_copy)

                async with self.sessions() as session:
                    async with session.begin():
                        await self.repository.record_success(
                            session, source_key, profile_ref.profile_id
                        )
                return result, profile_ref

            except SourceAccessFailure as exc:
                should_rotate, is_quarantine, is_invalid = self.planner.classify_rotation_action(
                    exc.kind
                )

                health = health_map.get(profile_ref.profile_id)
                consecutive = health.consecutive_failures if health else 0
                cooldown_seconds = self.planner.calculate_cooldown(
                    consecutive, is_challenge=is_quarantine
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
                        )

                if not should_rotate:
                    raise
