"""DownloadRequestService — application service for managing download requests and items."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.core.errors import (
    InputSizeLimitError,
    RequestNotFoundError,
    SourceNotSupportedError,
    UrlExtractionError,
)
from mybots.core.ids import new_id
from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.jobs import JobRow
from mybots.downloads.models import (
    DownloadItemStatus,
    DownloadRequest,
    DownloadRequestAggregate,
    DownloadRequestCreateInput,
    DownloadRequestItem,
    DownloadRequestStatus,
)
from mybots.downloads.transitions import (
    calculate_aggregate_request_status,
    validate_item_transition,
)
from mybots.downloads.url_extractor import extract_urls
from mybots.downloads.url_hash import compute_url_hash
from mybots.logging import sanitize_url

if TYPE_CHECKING:
    from mybots.delivery.reconciler import DeliveryReconciler
    from mybots.downloads.repository import DownloadRepository
    from mybots.jobs.service import JobService
    from mybots.sources.registry import SourceRegistry
    from mybots.sources.repository import SourceRepository

log = structlog.get_logger(__name__)


def _now() -> datetime:
    return datetime.now(tz=UTC)


class DownloadRequestService:
    """Coordinates URL extraction, source matching, request creation, and lifecycle transitions."""

    def __init__(
        self,
        repository: DownloadRepository,
        source_registry: SourceRegistry,
        source_repository: SourceRepository,
        job_service: JobService | None = None,
        max_items_per_request: int = 10,
        max_raw_input_length: int = 4096,
        max_url_length: int = 2048,
    ) -> None:
        self._repo = repository
        self._source_registry = source_registry
        self._source_repo = source_repository
        self._job_service = job_service
        self._max_items = max_items_per_request
        self._max_raw_input_length = max_raw_input_length
        self._max_url_length = max_url_length
        self._delivery_reconciler: DeliveryReconciler | None = None

    @property
    def source_keys(self) -> frozenset[str]:
        return self._source_registry.registered_keys

    def set_delivery_reconciler(self, reconciler: DeliveryReconciler) -> None:
        self._delivery_reconciler = reconciler

    async def create_request(
        self,
        session: AsyncSession,
        inp: DownloadRequestCreateInput,
    ) -> DownloadRequestAggregate:
        """Create or retrieve (if idempotent update/origin replay) a download request.

        Raises:
            InputSizeLimitError: if raw input or URL length exceeds limits.
            UrlExtractionError: if no valid HTTP/HTTPS URLs are found.
        """
        # E21: Enforce input length limit before persistence
        if len(inp.raw_input) > self._max_raw_input_length:
            raise InputSizeLimitError(
                f"Raw input length ({len(inp.raw_input)}) exceeds maximum allowed ({self._max_raw_input_length})."
            )

        urls = extract_urls(inp.raw_input, max_items=self._max_items)
        if not urls:
            raise UrlExtractionError("No valid HTTP/HTTPS URLs found in message.")

        for url in urls:
            if len(url) > self._max_url_length:
                raise InputSizeLimitError(
                    f"URL length ({len(url)}) exceeds maximum allowed ({self._max_url_length})."
                )

        # Load enabled sources from DB to match URLs
        db_sources = await self._source_repo.list_all(session)

        request_id = new_id()
        now = _now()

        items: list[DownloadRequestItem] = []
        item_source_keys: dict[UUID, str] = {}
        queue_keys: dict[UUID, str | None] = {}

        for idx, url in enumerate(urls, start=1):
            url_hash = compute_url_hash(url)

            # Match with registered sources
            try:
                matched = self._source_registry.match_source(url, db_sources)
            except ValueError as exc:
                raise SourceNotSupportedError(url) from exc
            if matched is None:
                # Never persist a job that cannot be dispatched.  A generic_web
                # adapter may be registered as the explicit fallback later; in
                # its absence this is a deterministic domain error.
                raise SourceNotSupportedError(url)
            source_id: UUID | None = None
            source_key: str = "unknown"
            normalized_url: str | None = None

            db_source, adapter = matched
            source_id = db_source.id
            source_key = db_source.key
            try:
                norm = await adapter.normalize(url)
                normalized_url = norm.normalized_url
            except (SourceNotSupportedError, ValueError) as exc:
                log.warning(
                    "url_normalization_failed",
                    url=sanitize_url(url),
                    adapter=adapter.key,
                    error=type(exc).__name__,
                )
                raise SourceNotSupportedError(url) from exc

            # E9: When enqueued, initial durable item status is QUEUED
            item_id = new_id()
            item_source_keys[item_id] = source_key
            queue_keys[item_id] = getattr(adapter, "concurrency_key", None)

            item = DownloadRequestItem(
                id=item_id,
                request_id=request_id,
                source_id=source_id,
                position=idx,
                action=inp.requested_action,
                status=DownloadItemStatus.QUEUED,
                original_url=url,
                normalized_url=normalized_url,
                url_hash=url_hash,
                external_id=None,
                options=dict(inp.options),
                error_code=None,
                error_message=None,
                created_at=now,
            )
            items.append(item)

        # E9: Initial request status is QUEUED matching items
        request = DownloadRequest(
            id=request_id,
            user_id=inp.user_id,
            chat_id=inp.chat_id,
            telegram_update_id=inp.telegram_update_id,
            telegram_message_id=inp.telegram_message_id,
            origin_kind=inp.origin_kind,
            origin_request_key=inp.origin_request_key,
            status=DownloadRequestStatus.QUEUED,
            raw_input=inp.raw_input,
            item_count=len(items),
            completed_count=0,
            failed_count=0,
            cancelled_count=0,
            created_at=now,
            correlation_id=inp.correlation_id or f"req_{request_id}",
        )

        persisted_req, persisted_items, created = await self._repo.create_request(
            session, request, items
        )

        # E9 & E20: Enqueue download jobs in the same transaction with clean payloads (no raw URL)
        if created and self._job_service is not None:
            from mybots.jobs.models import JobResourceClass

            for it in persisted_items:
                payload = {
                    "request_item_id": str(it.id),
                    "source_key": item_source_keys.get(it.id, "unknown"),
                    "action": it.action.value,
                }
                await self._job_service.enqueue(
                    session=session,
                    job_type="download",
                    resource_class=JobResourceClass.NETWORK,
                    idempotency_key=f"dl_item_{it.id}",
                    payload=payload,
                    payload_version=1,
                    priority=40,
                    concurrency_key=queue_keys.get(it.id),
                    owner_user_id=persisted_req.user_id,
                    request_id=persisted_req.id,
                    request_item_id=it.id,
                )

        log.info(
            "download_request_processed",
            request_id=str(persisted_req.id),
            created=created,
            item_count=len(persisted_items),
        )

        return DownloadRequestAggregate(request=persisted_req, items=persisted_items)

    async def get_request(
        self, session: AsyncSession, request_id: UUID
    ) -> DownloadRequestAggregate:
        """Fetch request aggregate by ID.

        Raises:
            RequestNotFoundError: if request does not exist.
        """
        agg = await self._repo.get_aggregate(session, request_id)
        if agg is None:
            raise RequestNotFoundError(str(request_id))
        return agg

    async def cancel_request(
        self, session: AsyncSession, request_id: UUID
    ) -> DownloadRequestAggregate:
        """Cancel non-terminal request and items, and cancel linked non-terminal durable jobs."""
        agg = await self._repo.cancel_request(session, request_id, _now())
        if agg is None:
            raise RequestNotFoundError(str(request_id))

        # E10: Cancel all active/pending jobs linked to this request or its items
        if self._job_service is not None:
            item_ids = [it.id for it in agg.items]
            active_statuses = ["pending", "retry_wait", "leased", "running"]
            stmt = (
                select(JobRow.id)
                .where((JobRow.request_id == request_id) | (JobRow.request_item_id.in_(item_ids)))
                .where(JobRow.status.in_(active_statuses))
            )
            job_ids = (await session.execute(stmt)).scalars().all()
            for jid in job_ids:
                await self._job_service.cancel_job(session, jid)

        log.info("download_request_cancelled", request_id=str(request_id))
        if self._delivery_reconciler is not None:
            await self._delivery_reconciler.reconcile(session, request_id)
        return agg

    async def transition_item_status(
        self,
        session: AsyncSession,
        item_id: UUID,
        target_status: DownloadItemStatus,
        error_code: str | None = None,
        error_message: str | None = None,
        normalized_url: str | None = None,
        external_id: str | None = None,
    ) -> DownloadRequestAggregate:
        """Atomically transition item status and update parent request aggregate coherently.

        Uses PostgreSQL FOR UPDATE locking to enforce valid transitions and prevent concurrent races.
        """
        # 1. Lock item row
        item_stmt = (
            select(DownloadRequestItemRow)
            .where(DownloadRequestItemRow.id == item_id)
            .with_for_update()
        )
        item_row = (await session.execute(item_stmt)).scalar_one_or_none()
        if item_row is None:
            raise RequestNotFoundError(f"Item {item_id} not found")

        current_status = DownloadItemStatus(item_row.status)

        # 2. E7: Enforce transition rules
        validate_item_transition(current_status, target_status)

        # 3. Update item attributes
        now = _now()
        item_row.status = target_status.value
        if error_code is not None:
            item_row.error_code = error_code
        if error_message is not None:
            item_row.error_message = error_message[:2048]
        if normalized_url is not None:
            item_row.normalized_url = normalized_url
        if external_id is not None:
            item_row.external_id = external_id

        if target_status == DownloadItemStatus.RUNNING and item_row.started_at is None:
            item_row.started_at = now
        elif target_status.is_terminal and item_row.finished_at is None:
            item_row.finished_at = now

        # 4. E8: Lock and update parent request aggregate in the same transaction
        req_stmt = (
            select(DownloadRequestRow)
            .where(DownloadRequestRow.id == item_row.request_id)
            .with_for_update()
        )
        req_row = (await session.execute(req_stmt)).scalar_one_or_none()
        new_req_status: DownloadRequestStatus | None = None
        if req_row is not None:
            items_stmt = select(DownloadRequestItemRow.status).where(
                DownloadRequestItemRow.request_id == req_row.id
            )
            all_statuses = [
                DownloadItemStatus(s) for s in (await session.execute(items_stmt)).scalars().all()
            ]
            new_req_status = calculate_aggregate_request_status(all_statuses)

            req_row.completed_item_count = sum(
                1 for s in all_statuses if s == DownloadItemStatus.COMPLETED
            )
            req_row.failed_item_count = sum(
                1 for s in all_statuses if s == DownloadItemStatus.FAILED
            )
            req_row.cancelled_item_count = sum(
                1 for s in all_statuses if s == DownloadItemStatus.CANCELLED
            )
            req_row.status = new_req_status.value

            if new_req_status == DownloadRequestStatus.RUNNING and req_row.started_at is None:
                req_row.started_at = now
            elif new_req_status.is_terminal and req_row.finished_at is None:
                req_row.finished_at = now

        await session.flush()
        if (
            req_row is not None
            and new_req_status is not None
            and new_req_status.is_terminal
            and self._delivery_reconciler is not None
        ):
            await self._delivery_reconciler.reconcile(session, item_row.request_id)
        agg = await self._repo.get_aggregate(session, item_row.request_id)
        if agg is None:
            raise RuntimeError(
                f"Download request aggregate {item_row.request_id} not found after item transition"
            )
        return agg

    async def recalculate_status(
        self, session: AsyncSession, request_id: UUID
    ) -> DownloadRequestAggregate:
        """Recompute aggregate status and persist."""
        agg = await self.get_request(session, request_id)
        item_statuses = [item.status for item in agg.items]
        new_status = calculate_aggregate_request_status(item_statuses)

        if new_status != agg.request.status:
            await self._repo.update_request_aggregate_status(session, request_id, new_status)
            agg = await self.get_request(session, request_id)

        return agg
