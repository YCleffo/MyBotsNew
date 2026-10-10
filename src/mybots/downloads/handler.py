from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.db.models.downloads import DownloadRequestItemRow
from mybots.db.models.media import MediaAssetRow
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
        max_total_bytes_per_item: int | None = None,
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
        self.max_total_bytes_per_item = max_total_bytes_per_item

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
        if kind == "document":
            with file_path.open("rb") as document:
                signature = document.read(5)
            if mime_type == "application/pdf" and signature == b"%PDF-":
                return MediaInspectionResult(mime_type="application/pdf", container="pdf")
            raise MediaProbeError("unsupported document payload")
        raw = await self.media_probe.probe(file_path)
        return normalize_ffprobe(raw, mime_type)

    def _asset_file_is_valid(self, asset: MediaAssetRow) -> bool:
        if asset.state != "available" or asset.size_bytes is None:
            return False
        try:
            path = self.storage.resolve_path(asset.storage_key)
            return path.is_file() and path.stat().st_size == asset.size_bytes
        except OSError:
            return False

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
        try:
            resolved = await adapter.resolve(
                DownloadContext(item_id, original_url, normalized_url, action)
            )
        except Exception as exc:
            raise self._job_error(exc) from exc
        context.raise_if_cancelled()

        reservations: list[tuple[FetchSpec, str, UUID, str]] = []
        consumed_bytes = 0
        total_limit = resolved.max_total_bytes
        if total_limit is None:
            total_limit = self.max_total_bytes_per_item
        # TX 2: persist graph and asset reservations only.
        async with self.sessions() as session:
            async with session.begin():
                graph = await self.media.persist_resolved_content(
                    session, resolved, item_id, source.id
                )
                available_assets = (
                    (
                        await session.execute(
                            select(MediaAssetRow).where(
                                MediaAssetRow.media_item_id.in_(graph.media_item_ids),
                                MediaAssetRow.state == "available",
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                requested_keys = {
                    variant.fetch_spec.variant_key
                    for resolved_item in resolved.items
                    for variant in resolved_item.variants
                    if variant.fetch_spec is not None
                }
                consumed_bytes = sum(
                    asset.size_bytes or 0
                    for asset in available_assets
                    if asset.variant_key in requested_keys and self._asset_file_is_valid(asset)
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
                            (
                                "audio"
                                if variant.kind == "audio"
                                else "thumbnail"
                                if variant.kind == "image" and resolved.source == "youtube"
                                else "original"
                            ),
                        )
                        valid_available = self._asset_file_is_valid(asset)
                        if not valid_available:
                            if asset.state == "available":
                                await self.media.repository.mark_asset_creating(session, asset.id)
                            reservations.append((variant.fetch_spec, key, asset.id, variant.kind))

        # Fetch/store is outside DB; every asset finalization is a short TX.
        for index, (spec, storage_key, asset_id, kind) in enumerate(reservations):
            try:
                context.raise_if_cancelled()
                if total_limit is not None and consumed_bytes >= total_limit:
                    self._check_collection_budget(consumed_bytes + 1, total_limit)
                final_path = self.storage.resolve_path(storage_key)
                if final_path.is_file():
                    import hashlib

                    digest = hashlib.sha256(final_path.read_bytes()).hexdigest()
                    size_bytes = final_path.stat().st_size
                    self._check_collection_budget(consumed_bytes + size_bytes, total_limit)
                    inspection = await self._inspect(final_path, kind, None)
                else:
                    async with self.fetch_backends.require(spec.backend_key).stream(
                        spec
                    ) as response:

                        async def cancellable_chunks(
                            budget_start: int = consumed_bytes,
                            asset_limit: int | None = spec.max_bytes,
                        ) -> AsyncIterator[bytes]:
                            incoming = 0
                            async for chunk in response.chunks:
                                context.raise_if_cancelled()
                                incoming += len(chunk)
                                if asset_limit is not None and incoming > asset_limit:
                                    raise PermanentJobError(
                                        "Asset exceeds size limit", "asset_size_limit_exceeded"
                                    )
                                self._check_collection_budget(budget_start + incoming, total_limit)
                                yield chunk

                        stored = await self.storage.write_async_stream(
                            cancellable_chunks(), storage_key
                        )
                    final_path = self.storage.resolve_path(storage_key)
                    size_bytes, digest = stored.size_bytes, stored.sha256
                    inspection = await self._inspect(final_path, kind, response.content_type)
                consumed_bytes += size_bytes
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
                            for _spec, _key, remaining_id, _kind in reservations[index:]:
                                await self.media.repository.mark_asset_failed(session, remaining_id)
                raise mapped from exc

        # TX final: DownloadRequestService recomputes the parent aggregate.
        async with self.sessions() as session:
            async with session.begin():
                await self.download_service.transition_item_status(
                    session, item_id, DownloadItemStatus.COMPLETED
                )
        return JobResult(True, {"request_item_id": str(item_id)})

    def _check_collection_budget(self, total: int, limit: int | None = None) -> None:
        if limit is None:
            limit = self.max_total_bytes_per_item
        if limit is not None and total > limit:
            raise PermanentJobError(
                "Collection exceeds configured total size limit", "collection_size_limit_exceeded"
            )
