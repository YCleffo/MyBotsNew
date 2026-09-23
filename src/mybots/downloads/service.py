"""DownloadRequestService — application service for managing download requests and items."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.core.errors import RequestNotFoundError, UrlExtractionError
from mybots.core.ids import new_id
from mybots.downloads.models import (
    DownloadItemStatus,
    DownloadRequest,
    DownloadRequestAggregate,
    DownloadRequestCreateInput,
    DownloadRequestItem,
    DownloadRequestStatus,
)
from mybots.downloads.transitions import calculate_aggregate_request_status
from mybots.downloads.url_extractor import extract_urls
from mybots.downloads.url_hash import compute_url_hash

if TYPE_CHECKING:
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
    ) -> None:
        self._repo = repository
        self._source_registry = source_registry
        self._source_repo = source_repository
        self._job_service = job_service
        self._max_items = max_items_per_request

    async def create_request(
        self,
        session: AsyncSession,
        inp: DownloadRequestCreateInput,
    ) -> DownloadRequestAggregate:
        """Create or retrieve (if idempotent update replay) a download request with extracted URL items.

        Raises:
            UrlExtractionError: if no valid HTTP/HTTPS URLs are found in ``raw_input``.
        """
        urls = extract_urls(inp.raw_input, max_items=self._max_items)
        if not urls:
            raise UrlExtractionError("No valid HTTP/HTTPS URLs found in message.")

        # Load enabled sources from DB to match URLs
        db_sources = await self._source_repo.list_all(session)

        request_id = new_id()
        now = _now()

        items: list[DownloadRequestItem] = []
        for idx, url in enumerate(urls, start=1):
            url_hash = compute_url_hash(url)

            # Match with registered sources
            matched = self._source_registry.match_source(url, db_sources)
            source_id: UUID | None = None
            normalized_url: str | None = None

            if matched is not None:
                db_source, adapter = matched
                source_id = db_source.id
                try:
                    norm = await adapter.normalize(url)
                    normalized_url = norm.normalized_url
                except Exception as exc:
                    log.warning(
                        "url_normalization_failed",
                        url=url,
                        adapter=adapter.key,
                        error=str(exc),
                    )

            item = DownloadRequestItem(
                id=new_id(),
                request_id=request_id,
                source_id=source_id,
                position=idx,
                action=inp.requested_action,
                status=DownloadItemStatus.RECEIVED
                if normalized_url is None
                else DownloadItemStatus.NORMALIZED,
                original_url=url,
                normalized_url=normalized_url,
                url_hash=url_hash,
                external_id=None,
                options={},
                error_code=None,
                error_message=None,
                created_at=now,
            )
            items.append(item)

        request = DownloadRequest(
            id=request_id,
            user_id=inp.user_id,
            chat_id=inp.chat_id,
            telegram_update_id=inp.telegram_update_id,
            telegram_message_id=inp.telegram_message_id,
            status=DownloadRequestStatus.RECEIVED,
            requested_action=inp.requested_action,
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

        # Integrate with jobs engine: enqueue download job for each item
        if created and self._job_service is not None:
            from mybots.jobs.models import JobResourceClass

            for it in persisted_items:
                payload = {
                    "request_id": str(persisted_req.id),
                    "request_item_id": str(it.id),
                    "original_url": it.original_url,
                    "url_hash": it.url_hash,
                    "source_id": str(it.source_id) if it.source_id else None,
                    "action": it.action.value,
                }
                await self._job_service.enqueue(
                    session=session,
                    job_type="download",
                    resource_class=JobResourceClass.NETWORK,
                    idempotency_key=f"dl_item_{it.id}",
                    payload=payload,
                    payload_version=1,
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
        """Cancel non-terminal request and its non-terminal items (idempotent)."""
        agg = await self._repo.cancel_request(session, request_id, _now())
        if agg is None:
            raise RequestNotFoundError(str(request_id))
        log.info("download_request_cancelled", request_id=str(request_id))
        return agg

    async def recalculate_status(
        self, session: AsyncSession, request_id: UUID
    ) -> DownloadRequestAggregate:
        """Recompute aggregate status from current item statuses and persist."""
        agg = await self.get_request(session, request_id)
        item_statuses = [item.status for item in agg.items]
        new_status = calculate_aggregate_request_status(item_statuses)

        if new_status != agg.request.status:
            await self._repo.update_request_aggregate_status(session, request_id, new_status)
            agg = await self.get_request(session, request_id)

        return agg
