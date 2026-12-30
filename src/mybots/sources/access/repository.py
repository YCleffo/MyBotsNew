"""Durable repository operations for external source authentication profile health."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.db.models.sources import SourceAuthProfileRow
from mybots.sources.access.models import (
    AuthProfileHealth,
    ProfileHealthState,
    SourceAccessFailureKind,
)


class AuthProfileRepository:
    async def source_cooldown_remaining(self, session: AsyncSession, source_key: str) -> float:
        remaining = await session.scalar(
            text("""
                SELECT EXTRACT(EPOCH FROM cooldown_until - now())::double precision
                FROM sources.access_cooldowns
                WHERE source_key = :source_key AND cooldown_until > now()
            """),
            {"source_key": source_key},
        )
        return float(remaining or 0)

    async def extend_source_cooldown(
        self, session: AsyncSession, source_key: str, seconds: float
    ) -> None:
        await session.execute(
            text("""
                INSERT INTO sources.access_cooldowns (source_key, cooldown_until)
                VALUES (:source_key, now() + make_interval(secs => CAST(:seconds AS double precision)))
                ON CONFLICT (source_key) DO UPDATE
                SET cooldown_until = GREATEST(
                    access_cooldowns.cooldown_until, EXCLUDED.cooldown_until
                )
            """),
            {"source_key": source_key, "seconds": seconds},
        )

    """Manages persistent health, cooldown, quarantine states, and distributed leases in sources.auth_profiles."""

    async def get_or_create(
        self, session: AsyncSession, source_key: str, profile_key: str
    ) -> SourceAuthProfileRow:
        now = datetime.now(UTC)
        await session.execute(
            pg_insert(SourceAuthProfileRow)
            .values(
                id=uuid.uuid4(),
                source_key=source_key,
                profile_key=profile_key,
                state=ProfileHealthState.UNKNOWN.value,
                consecutive_failures=0,
                last_seen_at=now,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_nothing(constraint="uq_source_auth_profiles_source_profile")
        )
        row = (
            await session.execute(
                select(SourceAuthProfileRow)
                .where(
                    SourceAuthProfileRow.source_key == source_key,
                    SourceAuthProfileRow.profile_key == profile_key,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()

        if row is None:
            raise RuntimeError("Profile insert did not become visible")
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
                material_revision=row.material_revision,
                lease_owner=row.lease_owner,
                lease_token=row.lease_token,
                lease_until=row.lease_until,
            )
        return result

    async def record_success(
        self,
        session: AsyncSession,
        source_key: str,
        profile_key: str,
        *,
        expected_revision: str | None = None,
    ) -> None:
        row = await self.get_or_create(session, source_key, profile_key)
        if expected_revision is not None and row.material_revision != expected_revision:
            return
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
        expected_revision: str | None = None,
    ) -> None:
        row = await self.get_or_create(session, source_key, profile_key)
        if expected_revision is not None and row.material_revision != expected_revision:
            return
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
            row.cooldown_until = now + timedelta(seconds=cooldown_seconds)
        else:
            row.state = ProfileHealthState.COOLDOWN.value
            row.cooldown_until = now + timedelta(seconds=cooldown_seconds)

    async def reset_modified_profile(
        self,
        session: AsyncSession,
        source_key: str,
        profile_key: str,
        material_revision: str | None = None,
    ) -> None:
        """Reset profile state to unknown when operator replaces or modifies the cookie file."""
        row = await self.get_or_create(session, source_key, profile_key)
        if row.material_revision != material_revision:
            now = datetime.now(UTC)
            if row.cooldown_until is None or row.cooldown_until <= now:
                row.state = ProfileHealthState.UNKNOWN.value
                row.consecutive_failures = 0
                row.cooldown_until = None
            if material_revision is not None:
                row.material_revision = material_revision
            row.last_seen_at = now
            row.updated_at = now

    async def renew_lease(
        self,
        session: AsyncSession,
        source_key: str,
        profile_key: str,
        lease_token: uuid.UUID,
        lease_seconds: int,
    ) -> bool:
        row = (
            await session.execute(
                select(SourceAuthProfileRow)
                .where(
                    SourceAuthProfileRow.source_key == source_key,
                    SourceAuthProfileRow.profile_key == profile_key,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        now = datetime.now(UTC)
        if row is None or row.lease_token != lease_token or not row.lease_until:
            return False
        if row.lease_until <= now:
            return False
        row.lease_until = now + timedelta(seconds=lease_seconds)
        row.updated_at = now
        return True

    async def acquire_lease(
        self,
        session: AsyncSession,
        source_key: str,
        profile_key: str,
        owner: str,
        lease_seconds: int = 60,
    ) -> uuid.UUID | None:
        """Atomically claim a lease on the profile row if free or expired. Returns lease_token if acquired, else None."""
        now = datetime.now(UTC)
        row = await self.get_or_create(session, source_key, profile_key)

        if row.lease_until is not None and row.lease_until > now:
            return None

        token = uuid.uuid4()
        row.lease_owner = owner
        row.lease_token = token
        row.lease_until = now + timedelta(seconds=lease_seconds)
        row.updated_at = now
        await session.flush()
        return token

    async def release_lease(
        self,
        session: AsyncSession,
        source_key: str,
        profile_key: str,
        lease_token: uuid.UUID,
    ) -> bool:
        """Atomically release an acquired lease if lease_token matches."""
        row = (
            await session.execute(
                select(SourceAuthProfileRow)
                .where(
                    SourceAuthProfileRow.source_key == source_key,
                    SourceAuthProfileRow.profile_key == profile_key,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if row is None or row.lease_token != lease_token:
            return False
        row.lease_owner = None
        row.lease_token = None
        row.lease_until = None
        row.updated_at = datetime.now(UTC)
        await session.flush()
        return True
