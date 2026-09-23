"""Source repository protocol.

Concrete implementation: ``mybots.db.repositories.sources``.
"""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mybots.sources.models import Source


class SourceRepository(Protocol):
    """Persistence interface for ``sources.sources``."""

    async def list_all(self, session: AsyncSession) -> list[Source]:
        """Return all source rows (enabled and disabled)."""
        ...

    async def list_enabled(self, session: AsyncSession) -> list[Source]:
        """Return enabled sources ordered by sort_order ASC."""
        ...

    async def get_by_key(self, session: AsyncSession, key: str) -> Source | None:
        """Return source by its business key, or None."""
        ...

    async def get_by_adapter_key(self, session: AsyncSession, adapter_key: str) -> Source | None:
        """Return source by adapter_key, or None."""
        ...

    async def set_enabled(self, session: AsyncSession, source_id: UUID, enabled: bool) -> None:
        """Enable or disable a source row."""
        ...
