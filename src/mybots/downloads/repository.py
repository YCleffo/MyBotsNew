"""Repository protocol for downloads domain."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mybots.downloads.models import (
    DownloadItemStatus,
    DownloadRequest,
    DownloadRequestAggregate,
    DownloadRequestItem,
    DownloadRequestStatus,
)


class DownloadRepository(Protocol):
    """Persistence interface for downloads schema."""

    async def get_request(self, session: AsyncSession, request_id: UUID) -> DownloadRequest | None:
        """Fetch request by ID."""
        ...

    async def get_by_telegram_update_id(
        self, session: AsyncSession, telegram_update_id: int
    ) -> DownloadRequest | None:
        """Fetch request by Telegram update ID for idempotency check."""
        ...

    async def get_by_origin_key(
        self, session: AsyncSession, origin_kind: str, origin_request_key: str
    ) -> DownloadRequest | None:
        """Fetch request by transport-neutral origin kind and key."""
        ...

    async def get_aggregate(
        self, session: AsyncSession, request_id: UUID
    ) -> DownloadRequestAggregate | None:
        """Fetch request along with its ordered items."""
        ...

    async def create_request(
        self,
        session: AsyncSession,
        request: DownloadRequest,
        items: list[DownloadRequestItem],
    ) -> tuple[DownloadRequest, list[DownloadRequestItem], bool]:
        """Atomically persist a request and its items.

        Returns (request, items, created). If telegram_update_id exists,
        returns existing record with ``created=False``.
        """
        ...

    async def cancel_request(
        self, session: AsyncSession, request_id: UUID, cancelled_at: datetime
    ) -> DownloadRequestAggregate | None:
        """Mark eligible non-terminal request and its non-terminal items as cancelled."""
        ...

    async def update_item_status(
        self,
        session: AsyncSession,
        item_id: UUID,
        target_status: DownloadItemStatus,
        error_code: str | None = None,
        error_message: str | None = None,
        normalized_url: str | None = None,
        external_id: str | None = None,
    ) -> DownloadRequestItem | None:
        """Update an item's status and optional error/metadata fields."""
        ...

    async def update_request_aggregate_status(
        self,
        session: AsyncSession,
        request_id: UUID,
        status: DownloadRequestStatus,
    ) -> None:
        """Update request status and counts from items."""
        ...
