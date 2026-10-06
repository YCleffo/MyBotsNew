from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.db.models.downloads import DownloadRequestItemRow
from mybots.downloads.models import DownloadAction, DownloadItemStatus
from mybots.jobs.models import JobExecutionContext, JobResult
from mybots.media.image_probe import ImageProbe
from mybots.media.probe import (
    MediaInspectionResult,
    MediaProbe,
    MediaProbeError,
    normalize_ffprobe,
)
from mybots.media.service import MediaService
from mybots.sources.fetch import FetchBackendRegistry, FetchSpec
from mybots.sources.models import DownloadContext
from mybots.storage.http import (
    DnsResolutionError,
    NetworkTransportError,
    RemoteHttpStatusError,
    SafeHttpError,
)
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
        media_probe: MediaProbe | None = None,
        image_probe: ImageProbe | None = None,
    ) -> None:
        self.sessions = session_factory
        self.download_service = download_service
        self.sources = sources
        self.source_repository = source_repository
        self.media = media
        self.storage = storage
        self.fetch_backends = fetch_backends
        self.media_probe = media_probe or MediaProbe()
        self.image_probe = image_probe or ImageProbe()

    @staticmethod
    def _job_error(exc: Exception) -> Exception:
        if isinstance(exc, RemoteHttpStatusError) and exc.status_code in {
            408,
            429,
            500,
            502,
            503,
            504,
        }:
            return RetryableJobError(
                "Remote server is temporarily unavailable", "remote_http_retryable"
            )
        if isinstance(exc, (NetworkTransportError, DnsResolutionError)):
            return RetryableJobError("Remote network failure", "remote_network")
        if isinstance(exc, SafeHttpError):
            return PermanentJobError("Remote asset was rejected", "remote_rejected")
        if isinstance(exc, (MediaProbeError, ValueError)):
            return PermanentJobError("Downloaded content is not valid media", "invalid_media")
        return exc

    async def _inspect(self, path: Path, kind: str, mime_type: str | None) -> MediaInspectionResult:
        file_path = path
        if kind == "image":
            return self.image_probe.inspect(file_path, mime_type)
        raw = await self.media_probe.probe(file_path)
        return normalize_ffprobe(raw, mime_type)

    async def execute(self, context: JobExecutionContext, payload: Mapping[str, Any]) -> JobResult:
        item_id = UUID(str(payload["request_item_id"]))
        context.raise_if_cancelled()
        # TX 1: short status/read transaction.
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
                matched = self.sources.match_source(
                    item.original_url, await self.source_repository.list_all(session)
                )
                if matched is None:
                    return JobResult(
                        False, error_code="source_not_supported", error_message="No source adapter"
                    )
                source, adapter = matched
                original_url, normalized_url, action = (
                    item.original_url,
                    item.normalized_url or item.original_url,
                    item.action,
                )

        # Network resolver executes outside any SQL transaction.
        resolved = await adapter.resolve(
            DownloadContext(item_id, original_url, normalized_url, action)
        )
        context.raise_if_cancelled()

        reservations: list[tuple[FetchSpec, str, UUID, str]] = []
        # TX 2: persist graph and asset reservations only.
        async with self.sessions() as session:
            async with session.begin():
                graph = await self.media.persist_resolved_content(
                    session, resolved, item_id, source.id
                )
                if action != DownloadAction.METADATA_ONLY.value:
                    for resolved_item, media_item_id in zip(
                        resolved.items, graph.media_item_ids, strict=True
                    ):
                        variant = next(
                            (value for value in resolved_item.variants if value.fetch_spec), None
                        )
                        if variant is None or variant.fetch_spec is None:
                            raise ValueError("resolved item has no fetchable variant")
                        key = f"assets/{media_item_id}/{variant.fetch_spec.variant_key}"
                        asset = await self.media.repository.reserve_asset(
                            session,
                            media_item_id,
                            variant.fetch_spec.variant_key,
                            key,
                            "asset",
                            variant.kind,
                        )
                        if asset.state != "available":
                            reservations.append((variant.fetch_spec, key, asset.id, variant.kind))

        # Fetch/store is outside DB; every asset finalization is a short TX.
        for spec, storage_key, asset_id, kind in reservations:
            try:
                context.raise_if_cancelled()
                final_path = self.storage.resolve_path(storage_key)
                if final_path.is_file():
                    import hashlib

                    digest = hashlib.sha256(final_path.read_bytes()).hexdigest()
                    size_bytes = final_path.stat().st_size
                    inspection = await self._inspect(final_path, kind, None)
                else:
                    async with self.fetch_backends.require(spec.backend_key).stream(
                        spec
                    ) as response:

                        async def cancellable_chunks() -> AsyncIterator[bytes]:
                            async for chunk in response.chunks:
                                context.raise_if_cancelled()
                                yield chunk

                        stored = await self.storage.write_async_stream(
                            cancellable_chunks(), storage_key
                        )
                    final_path = self.storage.resolve_path(storage_key)
                    size_bytes, digest = stored.size_bytes, stored.sha256
                    inspection = await self._inspect(final_path, kind, response.content_type)
                context.raise_if_cancelled()
                async with self.sessions() as session:
                    async with session.begin():
                        await self.media.repository.mark_asset_available(
                            session,
                            asset_id,
                            size_bytes=size_bytes,
                            sha256=digest,
                            mime_type=getattr(inspection, "mime_type", None),
                            inspection=inspection,
                        )
            except Exception as exc:
                mapped = self._job_error(exc)
                if isinstance(mapped, PermanentJobError):
                    async with self.sessions() as session:
                        async with session.begin():
                            await self.media.repository.mark_asset_failed(session, asset_id)
                raise mapped from exc

        # TX final: DownloadRequestService recomputes the parent aggregate.
        async with self.sessions() as session:
            async with session.begin():
                await self.download_service.transition_item_status(
                    session, item_id, DownloadItemStatus.COMPLETED
                )
        return JobResult(True, {"request_item_id": str(item_id)})
