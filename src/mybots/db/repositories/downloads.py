"""Concrete implementation of DownloadRepository using SQLAlchemy 2.x async."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.downloads.models import (
    DownloadAction,
    DownloadItemStatus,
    DownloadRequest,
    DownloadRequestAggregate,
    DownloadRequestItem,
    DownloadRequestStatus,
)


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _req_from_row(row: DownloadRequestRow) -> DownloadRequest:
    return DownloadRequest(
        id=row.id,
        user_id=row.user_id,
        chat_id=row.chat_id,
        telegram_update_id=row.telegram_update_id,
        telegram_message_id=row.telegram_message_id,
        origin_kind=row.origin_kind,
        origin_request_key=row.origin_request_key,
        status=DownloadRequestStatus(row.status),
        raw_input=row.raw_input or "",
        item_count=row.item_count,
        completed_count=row.completed_item_count,
        failed_count=row.failed_item_count,
        cancelled_count=row.cancelled_item_count,
        created_at=row.created_at,
        correlation_id=row.correlation_id,
        started_at=row.started_at,
        finished_at=row.finished_at,
        cancelled_at=row.cancelled_at,
    )


def _item_from_row(row: DownloadRequestItemRow) -> DownloadRequestItem:
    return DownloadRequestItem(
        id=row.id,
        request_id=row.request_id,
        source_id=row.source_id,
        position=row.position,
        action=DownloadAction(row.action),
        status=DownloadItemStatus(row.status),
        original_url=row.original_url,
        normalized_url=row.normalized_url,
        url_hash=row.url_hash,
        external_id=row.external_id,
        options=row.options or {},
        error_code=row.error_code,
        error_message=row.error_message,
        created_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


class DownloadRepositoryImpl:
    """Concrete repository implementing ``DownloadRepository``."""

    async def get_request(
        self, session: AsyncSession, request_id: uuid.UUID
    ) -> DownloadRequest | None:
        row = await session.get(DownloadRequestRow, request_id)
        return _req_from_row(row) if row else None

    async def get_by_telegram_update_id(
        self, session: AsyncSession, telegram_update_id: int
    ) -> DownloadRequest | None:
        stmt = select(DownloadRequestRow).where(
            DownloadRequestRow.telegram_update_id == telegram_update_id
        )
        row = (await session.execute(stmt)).scalar_one_or_none()
        return _req_from_row(row) if row else None

    async def get_by_origin_key(
        self, session: AsyncSession, origin_kind: str, origin_request_key: str
    ) -> DownloadRequest | None:
        stmt = select(DownloadRequestRow).where(
            DownloadRequestRow.origin_kind == origin_kind,
            DownloadRequestRow.origin_request_key == origin_request_key,
        )
        row = (await session.execute(stmt)).scalar_one_or_none()
        return _req_from_row(row) if row else None

    async def get_aggregate(
        self, session: AsyncSession, request_id: uuid.UUID
    ) -> DownloadRequestAggregate | None:
        req_row = await session.get(DownloadRequestRow, request_id)
        if not req_row:
            return None

        items_stmt = (
            select(DownloadRequestItemRow)
            .where(DownloadRequestItemRow.request_id == request_id)
            .order_by(DownloadRequestItemRow.position)
        )
        item_rows = (await session.execute(items_stmt)).scalars().all()
        return DownloadRequestAggregate(
            request=_req_from_row(req_row),
            items=[_item_from_row(r) for r in item_rows],
        )

    async def create_request(
        self,
        session: AsyncSession,
        request: DownloadRequest,
        items: list[DownloadRequestItem],
    ) -> tuple[DownloadRequest, list[DownloadRequestItem], bool]:
        """Atomically insert a download request and its items with replay protection."""
        # 1. Fast path: check origin idempotency if key provided
        if request.origin_request_key and request.origin_kind:
            existing = await self.get_by_origin_key(
                session, request.origin_kind, request.origin_request_key
            )
            if existing is not None:
                agg = await self.get_aggregate(session, existing.id)
                if agg is None:
                    raise RuntimeError(f"Download request aggregate {existing.id} not found")
                return agg.request, agg.items, False

        # 2. Fast path: check telegram_update_id if provided
        if request.telegram_update_id is not None:
            existing = await self.get_by_telegram_update_id(session, request.telegram_update_id)
            if existing is not None:
                agg = await self.get_aggregate(session, existing.id)
                if agg is None:
                    raise RuntimeError(f"Download request aggregate {existing.id} not found")
                return agg.request, agg.items, False

        # 3. Attempt insert
        insert_stmt = pg_insert(DownloadRequestRow).values(
            id=request.id,
            user_id=request.user_id,
            chat_id=request.chat_id,
            telegram_update_id=request.telegram_update_id,
            telegram_message_id=request.telegram_message_id,
            origin_kind=request.origin_kind,
            origin_request_key=request.origin_request_key,
            correlation_id=request.correlation_id or f"req_{request.id}",
            status=request.status.value,
            raw_input=request.raw_input,
            item_count=len(items),
            completed_item_count=0,
            failed_item_count=0,
            cancelled_item_count=0,
            created_at=request.created_at,
        )

        if request.origin_request_key:
            insert_stmt = insert_stmt.on_conflict_do_nothing(
                index_elements=["origin_kind", "origin_request_key"],
                index_where=DownloadRequestRow.origin_request_key.is_not(None),
            )
        elif request.telegram_update_id is not None:
            insert_stmt = insert_stmt.on_conflict_do_nothing(
                index_elements=["telegram_update_id"],
            )

        insert_stmt = insert_stmt.returning(DownloadRequestRow.id)
        res = await session.execute(insert_stmt)
        inserted_id = res.scalar_one_or_none()

        if inserted_id is None:
            # Race detected: concurrent insertion won
            if request.origin_request_key and request.origin_kind:
                existing = await self.get_by_origin_key(
                    session, request.origin_kind, request.origin_request_key
                )
            elif request.telegram_update_id is not None:
                existing = await self.get_by_telegram_update_id(session, request.telegram_update_id)
            else:
                existing = None

            if existing is not None:
                agg = await self.get_aggregate(session, existing.id)
                if agg is None:
                    raise RuntimeError(f"Download request aggregate {existing.id} not found")
                return agg.request, agg.items, False

        # Insert items
        if items:
            for item in items:
                session.add(
                    DownloadRequestItemRow(
                        id=item.id,
                        request_id=request.id,
                        source_id=item.source_id,
                        position=item.position,
                        action=item.action.value,
                        status=item.status.value,
                        original_url=item.original_url,
                        normalized_url=item.normalized_url,
                        url_hash=item.url_hash,
                        external_id=item.external_id,
                        options=item.options,
                        error_code=item.error_code,
                        error_message=item.error_message,
                        created_at=item.created_at,
                        started_at=item.started_at,
                        finished_at=item.finished_at,
                    )
                )
            await session.flush()

        return request, items, True

    async def cancel_request(
        self, session: AsyncSession, request_id: uuid.UUID, cancelled_at: datetime
    ) -> DownloadRequestAggregate | None:
        """Cancel a request and all its non-terminal items."""
        terminal_request_statuses = [
            DownloadRequestStatus.COMPLETED.value,
            DownloadRequestStatus.PARTIALLY_COMPLETED.value,
            DownloadRequestStatus.FAILED.value,
            DownloadRequestStatus.CANCELLED.value,
        ]
        terminal_item_statuses = [
            DownloadItemStatus.COMPLETED.value,
            DownloadItemStatus.FAILED.value,
            DownloadItemStatus.CANCELLED.value,
        ]

        # Update non-terminal items to cancelled with finished_at set
        await session.execute(
            update(DownloadRequestItemRow)
            .where(DownloadRequestItemRow.request_id == request_id)
            .where(DownloadRequestItemRow.status.not_in(terminal_item_statuses))
            .values(
                status=DownloadItemStatus.CANCELLED.value,
                finished_at=cancelled_at,
            )
        )

        # Count item terminal totals
        completed = (
            await session.scalar(
                select(func.count())
                .select_from(DownloadRequestItemRow)
                .where(DownloadRequestItemRow.request_id == request_id)
                .where(DownloadRequestItemRow.status == DownloadItemStatus.COMPLETED.value)
            )
            or 0
        )
        failed = (
            await session.scalar(
                select(func.count())
                .select_from(DownloadRequestItemRow)
                .where(DownloadRequestItemRow.request_id == request_id)
                .where(DownloadRequestItemRow.status == DownloadItemStatus.FAILED.value)
            )
            or 0
        )
        cancelled = (
            await session.scalar(
                select(func.count())
                .select_from(DownloadRequestItemRow)
                .where(DownloadRequestItemRow.request_id == request_id)
                .where(DownloadRequestItemRow.status == DownloadItemStatus.CANCELLED.value)
            )
            or 0
        )

        # Update request status to cancelled if not already terminal
        await session.execute(
            update(DownloadRequestRow)
            .where(DownloadRequestRow.id == request_id)
            .where(DownloadRequestRow.status.not_in(terminal_request_statuses))
            .values(
                status=DownloadRequestStatus.CANCELLED.value,
                cancelled_at=cancelled_at,
                finished_at=cancelled_at,
                completed_item_count=completed,
                failed_item_count=failed,
                cancelled_item_count=cancelled,
            )
        )

        await session.flush()
        return await self.get_aggregate(session, request_id)

    async def update_item_status(
        self,
        session: AsyncSession,
        item_id: uuid.UUID,
        target_status: DownloadItemStatus,
        error_code: str | None = None,
        error_message: str | None = None,
        normalized_url: str | None = None,
        external_id: str | None = None,
    ) -> DownloadRequestItem | None:
        values: dict[str, object] = {"status": target_status.value}
        if error_code is not None:
            values["error_code"] = error_code
        if error_message is not None:
            values["error_message"] = error_message[:2048] if error_message else None
        if normalized_url is not None:
            values["normalized_url"] = normalized_url
        if external_id is not None:
            values["external_id"] = external_id

        if target_status == DownloadItemStatus.RUNNING:
            values["started_at"] = _now()
        elif target_status.is_terminal:
            values["finished_at"] = _now()

        stmt = (
            update(DownloadRequestItemRow)
            .where(DownloadRequestItemRow.id == item_id)
            .values(**values)
            .returning(DownloadRequestItemRow)
        )
        row = (await session.execute(stmt)).scalar_one_or_none()
        return _item_from_row(row) if row else None

    async def update_request_aggregate_status(
        self,
        session: AsyncSession,
        request_id: uuid.UUID,
        status: DownloadRequestStatus,
    ) -> None:
        completed = (
            await session.scalar(
                select(func.count())
                .select_from(DownloadRequestItemRow)
                .where(DownloadRequestItemRow.request_id == request_id)
                .where(DownloadRequestItemRow.status == DownloadItemStatus.COMPLETED.value)
            )
            or 0
        )
        failed = (
            await session.scalar(
                select(func.count())
                .select_from(DownloadRequestItemRow)
                .where(DownloadRequestItemRow.request_id == request_id)
                .where(DownloadRequestItemRow.status == DownloadItemStatus.FAILED.value)
            )
            or 0
        )
        cancelled = (
            await session.scalar(
                select(func.count())
                .select_from(DownloadRequestItemRow)
                .where(DownloadRequestItemRow.request_id == request_id)
                .where(DownloadRequestItemRow.status == DownloadItemStatus.CANCELLED.value)
            )
            or 0
        )

        values: dict[str, object] = {
            "status": status.value,
            "completed_item_count": completed,
            "failed_item_count": failed,
            "cancelled_item_count": cancelled,
        }
        if status == DownloadRequestStatus.RUNNING:
            values["started_at"] = _now()
        elif status.is_terminal:
            values["finished_at"] = _now()

        await session.execute(
            update(DownloadRequestRow).where(DownloadRequestRow.id == request_id).values(**values)
        )
        await session.flush()
