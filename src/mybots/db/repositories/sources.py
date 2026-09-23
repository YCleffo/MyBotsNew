"""Concrete source repository — persistence for sources.sources."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.db.models.sources import SourceRow
from mybots.sources.models import Source


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _source_from_row(row: SourceRow) -> Source:
    return Source(
        id=row.id,
        key=row.key,
        title=row.title,
        adapter_key=row.adapter_key,
        enabled=row.enabled,
        sort_order=row.sort_order,
        capabilities=dict(row.capabilities),
        public_config=dict(row.public_config),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SourceRepositoryImpl:
    """Concrete implementation of the ``SourceRepository`` protocol."""

    async def list_all(self, session: AsyncSession) -> list[Source]:
        result = await session.execute(
            select(SourceRow).order_by(SourceRow.sort_order, SourceRow.key)
        )
        return [_source_from_row(r) for r in result.scalars()]

    async def list_enabled(self, session: AsyncSession) -> list[Source]:
        result = await session.execute(
            select(SourceRow)
            .where(SourceRow.enabled.is_(True))
            .order_by(SourceRow.sort_order, SourceRow.key)
        )
        return [_source_from_row(r) for r in result.scalars()]

    async def get_by_key(self, session: AsyncSession, key: str) -> Source | None:
        result = await session.execute(select(SourceRow).where(SourceRow.key == key))
        row = result.scalar_one_or_none()
        return _source_from_row(row) if row else None

    async def get_by_adapter_key(self, session: AsyncSession, adapter_key: str) -> Source | None:
        result = await session.execute(
            select(SourceRow).where(SourceRow.adapter_key == adapter_key)
        )
        row = result.scalar_one_or_none()
        return _source_from_row(row) if row else None

    async def set_enabled(self, session: AsyncSession, source_id: uuid.UUID, enabled: bool) -> None:
        await session.execute(
            update(SourceRow)
            .where(SourceRow.id == source_id)
            .values(enabled=enabled, updated_at=_now())
        )
