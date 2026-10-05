from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.db.models.downloads import DownloadRequestItemRow
from mybots.downloads.models import DownloadAction, DownloadItemStatus
from mybots.jobs.models import JobExecutionContext, JobResult
from mybots.media.service import MediaService
from mybots.sources.fetch import FetchBackendRegistry
from mybots.sources.models import DownloadContext
from mybots.storage.service import StorageService


class DownloadJobHandler:
    job_type = "download"

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        download_service: Any,
        sources: Any,
        source_repository: Any,
        media: MediaService,
        storage: StorageService,
        fetch_backends: FetchBackendRegistry,
    ) -> None:
        (
            self.sessions,
            self.download_service,
            self.sources,
            self.source_repository,
            self.media,
            self.storage,
        ) = session_factory, download_service, sources, source_repository, media, storage
        self.fetch_backends = fetch_backends

    async def execute(self, context: JobExecutionContext, payload: Mapping[str, Any]) -> JobResult:
        context.raise_if_cancelled()
        item_id = UUID(str(payload["request_item_id"]))
        async with self.sessions() as session:
            async with session.begin():
                item = await session.get(DownloadRequestItemRow, item_id)
                if item is None:
                    return JobResult(
                        False,
                        error_code="request_item_not_found",
                        error_message="Request item not found",
                    )
                await self.download_service.transition_item_status(
                    session, item_id, DownloadItemStatus.RUNNING
                )
                rows = await self.source_repository.list_all(session)
                matched = self.sources.match_source(item.original_url, rows)
                if matched is None:
                    return JobResult(
                        False, error_code="source_not_supported", error_message="No source adapter"
                    )
                source, adapter = matched
                resolved = await adapter.resolve(
                    DownloadContext(
                        item.id,
                        item.original_url,
                        item.normalized_url or item.original_url,
                        item.action,
                    )
                )
                graph = await self.media.persist_resolved_content(
                    session, resolved, item.id, source.id
                )
                if item.action == DownloadAction.METADATA_ONLY.value:
                    await self.download_service.transition_item_status(
                        session, item_id, DownloadItemStatus.COMPLETED
                    )
                    return JobResult(
                        True, {"media_items": [str(value) for value in graph.media_item_ids]}
                    )
                # Fetching backends are intentionally resolved from FetchSpec, not item metadata.
                for resolved_item, media_item_id in zip(
                    resolved.items, graph.media_item_ids, strict=True
                ):
                    variant = next(
                        (value for value in resolved_item.variants if value.fetch_spec), None
                    )
                    if variant is None or variant.fetch_spec is None:
                        continue
                    key = f"assets/{media_item_id}/{variant.fetch_spec.variant_key}"
                    asset = await self.media.repository.reserve_asset(
                        session,
                        media_item_id,
                        variant.fetch_spec.variant_key,
                        key,
                        "asset",
                        variant.kind,
                    )
                    # Backend integration is completed by the runtime fetch service; avoid a hidden URL fallback here.
                    if asset.state == "available":
                        continue
                    async with self.fetch_backends.require(variant.fetch_spec.backend_key).stream(
                        variant.fetch_spec
                    ) as response:
                        stored = await self.storage.write_async_stream(response.chunks, key)
                    context.raise_if_cancelled()
                    await self.media.repository.mark_asset_available(
                        session,
                        asset.id,
                        size_bytes=stored.size_bytes,
                        sha256=stored.sha256,
                        mime_type=response.content_type,
                    )
                context.raise_if_cancelled()
                await self.download_service.transition_item_status(
                    session, item_id, DownloadItemStatus.COMPLETED
                )
        return JobResult(True, {"request_item_id": str(item_id)})
