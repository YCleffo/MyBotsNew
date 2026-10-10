"""Durable repository operations for external source authentication profile health."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.db.models.sources import SourceAuthProfileRow
from mybots.sources.access.models import (
    AuthProfileHealth,
    ProfileHealthState,
    SourceAccessFailureKind,
)


class AuthProfileRepository:
    """Manages persistent health, cooldown, and quarantine states in sources.auth_profiles."""

    async def get_or_create(
        self, session: AsyncSession, source_key: str, profile_key: str
    ) -> SourceAuthProfileRow:
        row = (
            await session.execute(
                select(SourceAuthProfileRow).where(
                    SourceAuthProfileRow.source_key == source_key,
                    SourceAuthProfileRow.profile_key == profile_key,
                )
            )
        ).scalar_one_or_none()

        now = datetime.now(UTC)
        if row is None:
            row = SourceAuthProfileRow(
                id=uuid.uuid4(),
                source_key=source_key,
                profile_key=profile_key,
                state=ProfileHealthState.UNKNOWN.value,
                consecutive_failures=0,
                last_seen_at=now,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            await session.flush()
        return row

    async def get_health_map(
        self, session: AsyncSession, source_key: str
    ) -> dict[str, AuthProfileHealth]:
        rows = (
            (
                await session.execute(
                    select(SourceAuthProfileRow).where(
                        SourceAuthProfileRow.source_key == source_key
                    )
                )
            )
            .scalars()
            .all()
        )
        result: dict[str, AuthProfileHealth] = {}
        for row in rows:
            try:
                state = ProfileHealthState(row.state)
            except ValueError:
                state = ProfileHealthState.UNKNOWN
            result[row.profile_key] = AuthProfileHealth(
                source_key=row.source_key,
                profile_id=row.profile_key,
                state=state,
                consecutive_failures=row.consecutive_failures,
                last_success_at=row.last_success_at,
                last_failure_at=row.last_failure_at,
                last_failure_code=row.last_failure_code,
                cooldown_until=row.cooldown_until,
                last_seen_at=row.last_seen_at,
            )
        return result

    async def record_success(
        self, session: AsyncSession, source_key: str, profile_key: str
    ) -> None:
        row = await self.get_or_create(session, source_key, profile_key)
        now = datetime.now(UTC)
        row.state = ProfileHealthState.HEALTHY.value
        row.consecutive_failures = 0
        row.last_success_at = now
        row.cooldown_until = None
        row.last_seen_at = now
        row.updated_at = now

    async def record_failure(
        self,
        session: AsyncSession,
        source_key: str,
        profile_key: str,
        kind: SourceAccessFailureKind,
        cooldown_seconds: float,
        *,
        quarantine: bool = False,
        invalid: bool = False,
    ) -> None:
        row = await self.get_or_create(session, source_key, profile_key)
        now = datetime.now(UTC)
        row.consecutive_failures += 1
        row.last_failure_at = now
        row.last_failure_code = kind.value
        row.last_seen_at = now
        row.updated_at = now

        if invalid:
            row.state = ProfileHealthState.INVALID.value
            row.cooldown_until = None
        elif quarantine:
            row.state = ProfileHealthState.QUARANTINED.value
            row.cooldown_until = now + timedelta(seconds=cooldown_seconds * 5)
        else:
            row.state = ProfileHealthState.COOLDOWN.value
            row.cooldown_until = now + timedelta(seconds=cooldown_seconds)

    async def reset_modified_profile(
        self, session: AsyncSession, source_key: str, profile_key: str
    ) -> None:
        """Reset profile state to unknown when operator replaces or modifies the cookie file."""
        row = (
            await session.execute(
                select(SourceAuthProfileRow).where(
                    SourceAuthProfileRow.source_key == source_key,
                    SourceAuthProfileRow.profile_key == profile_key,
                )
            )
        ).scalar_one_or_none()
        if row is not None:
            now = datetime.now(UTC)
            row.state = ProfileHealthState.UNKNOWN.value
            row.consecutive_failures = 0
            row.cooldown_until = None
            row.last_seen_at = now
            row.updated_at = now
