import asyncio
import hashlib
from collections.abc import AsyncIterator, Mapping
from contextlib import AsyncExitStack
from dataclasses import replace
from pathlib import Path
from typing import cast
from uuid import UUID

from sqlalchemy import func, select, true
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.core.types import JSONObject
from mybots.db.models.core import TelegramChatRow, TelegramIdentityRow, UserRow
from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.jobs import JobRow
from mybots.db.models.media import MediaAssetRow, MediaOriginRow
from mybots.downloads.models import DownloadAction, DownloadItemStatus
from mybots.downloads.quality import VideoQuality
from mybots.downloads.service import DownloadRequestService
from mybots.jobs.models import JobExecutionContext, JobResourceClass, JobResult
from mybots.jobs.service import JobService
from mybots.media.ffmpeg import FfmpegRunner
from mybots.media.image_probe import ImageProbe
from mybots.media.iphone import prepare_apple_media
from mybots.media.probe import (
    MediaInspectionResult,
    MediaProbe,
    MediaProbeError,
    normalize_ffprobe,
)
from mybots.media.service import MediaService
from mybots.media.video import VideoEngine
from mybots.sources.access.models import AuthProfileRef, SourceAccessFailure
from mybots.sources.bookmarks import BookmarkAdapter
from mybots.sources.fetch import FetchBackendRegistry, FetchSpec
from mybots.sources.models import DownloadContext
from mybots.sources.registry import SourceRegistry
from mybots.sources.repository import SourceRepository
from mybots.storage.http import (
    DnsResolutionError,
    NetworkTransportError,
    RemoteHttpStatusError,
    SafeHttpError,
)
from mybots.storage.service import StorageService


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class AcquisitionBudget:
    """Thread-safe / async tracker for collection size limit enforcement."""

    def __init__(self, consumed_bytes: int, total_limit: int | None) -> None:
        self.consumed_bytes = consumed_bytes
        self.total_limit = total_limit
        self._lock = asyncio.Lock()

    async def add_and_check(self, additional_bytes: int) -> None:
        async with self._lock:
            new_total = self.consumed_bytes + additional_bytes
            if self.total_limit is not None and new_total > self.total_limit:
                raise PermanentJobError(
                    "Collection exceeds configured total size limit",
                    "collection_size_limit_exceeded",
                )
            self.consumed_bytes = new_total


def _spec_payload(spec: FetchSpec) -> dict[str, object]:
    """Persist only public fetch intent and an opaque profile reference."""
    if spec.headers:
        raise PermanentJobError("Fetch headers cannot be stored in a job", "unsafe_fetch_intent")
    if spec.expires_at is not None:
        raise PermanentJobError("Expiring fetch intent cannot be queued", "expiring_fetch_intent")
    return {
        "backend_key": spec.backend_key,
        "locator": spec.locator,
        "variant_key": spec.variant_key,
        "metadata": spec.metadata,
        "max_bytes": spec.max_bytes,
        "source_key": spec.source_key,
        "auth_profile": {
            "source_key": spec.auth_profile.source_key,
            "profile_id": spec.auth_profile.profile_id,
        }
        if spec.auth_profile
        else None,
    }


def _spec_from_payload(raw: object) -> FetchSpec:
    if not isinstance(raw, dict):
        raise PermanentJobError("Missing asset fetch intent", "invalid_asset_job")
    data = cast(Mapping[str, object], raw)
    profile = data.get("auth_profile")
    auth_ref = None
    if isinstance(profile, dict):
        profile_data = cast(Mapping[str, object], profile)
        auth_ref = AuthProfileRef(str(profile_data["source_key"]), str(profile_data["profile_id"]))
    metadata = data.get("metadata")
    if not isinstance(metadata, dict):
        raise PermanentJobError("Invalid asset fetch metadata", "invalid_asset_job")
    return FetchSpec(
        backend_key=str(data["backend_key"]),
        locator=str(data["locator"]),
        variant_key=str(data["variant_key"]),
        metadata=cast(JSONObject, metadata),
        max_bytes=int(str(data["max_bytes"])) if data.get("max_bytes") is not None else None,
        auth_profile=auth_ref,
        source_key=str(data["source_key"]) if data.get("source_key") else None,
    )


class DownloadJobHandler:
    job_type = "download"

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        download_service: DownloadRequestService,
        sources: SourceRegistry,
        source_repository: SourceRepository,
        media: MediaService,
        storage: StorageService,
        fetch_backends: FetchBackendRegistry,
        media_probe: MediaProbe | None = None,
        image_probe: ImageProbe | None = None,
        max_total_bytes_per_item: int | None = None,
        max_acquisition_concurrency: int = 4,
        job_service: JobService | None = None,
        allowed_users_by_source: Mapping[str, frozenset[UUID]] | None = None,
        ffmpeg: FfmpegRunner | None = None,
        video: VideoEngine | None = None,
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
        self.video = video
        self.ffmpeg = ffmpeg
        self.max_total_bytes_per_item = max_total_bytes_per_item
        self.max_acquisition_concurrency = max_acquisition_concurrency
        self.job_service = job_service
        self.allowed_users_by_source = allowed_users_by_source or {}

    async def auth_allowed(self, session: AsyncSession, request_id: UUID, key: str) -> bool:
        owner = await session.scalar(
            select(DownloadRequestRow.user_id)
            .join(TelegramChatRow, TelegramChatRow.id == DownloadRequestRow.chat_id)
            .join(UserRow, UserRow.id == DownloadRequestRow.user_id)
            .join(TelegramIdentityRow, TelegramIdentityRow.user_id == UserRow.id)
            .where(
                DownloadRequestRow.id == request_id,
                UserRow.status == "active",
                TelegramChatRow.type == "private",
                TelegramChatRow.telegram_chat_id == TelegramIdentityRow.telegram_user_id,
            )
        )
        if owner is None:
            return False
        return owner in self.allowed_users_by_source.get(key, frozenset())

    @staticmethod
    def job_error(exc: Exception) -> Exception:
        if isinstance(exc, SourceAccessFailure):
            code = f"source_access_{exc.kind.value}"
            if exc.retryable:
                return RetryableJobError(
                    "Source is temporarily unavailable",
                    code,
                    retry_after_seconds=exc.cooldown_seconds,
                )
            return PermanentJobError("Source content is unavailable", code)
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

    async def acquire_single_asset(
        self,
        context: JobExecutionContext,
        spec: FetchSpec,
        storage_key: str,
        asset_id: UUID,
        kind: str,
        budget: AcquisitionBudget,
        semaphore: asyncio.Semaphore,
        request_item_id: UUID | None = None,
        total_limit: int | None = None,
    ) -> None:
        async with semaphore, AsyncExitStack() as files:
            context.raise_if_cancelled()
            final_path = self.storage.resolve_path(storage_key)
            temporary: Path | None = None
            convert = kind in {"video", "audio"}
            if final_path.is_file():
                inspection = await self._inspect(final_path, kind, None)
                if self.ffmpeg is not None and convert:
                    converted = await prepare_apple_media(
                        final_path,
                        kind,
                        inspection,
                        ffmpeg=self.ffmpeg,
                        video=self.video,
                        short_edge=spec.video_quality.edge,
                        preserve_original=spec.metadata.get("preserve_original") is True,
                        storage=self.storage,
                        max_bytes=spec.max_bytes,
                    )
                    if converted is not None:
                        self.storage.publish(converted, storage_key)
                        inspection = await self._inspect(
                            final_path, kind, "video/mp4" if kind == "video" else "audio/mpeg"
                        )
                digest = await asyncio.to_thread(_file_sha256, final_path)
                size_bytes = final_path.stat().st_size
                await budget.add_and_check(size_bytes)
            else:
                if budget.total_limit is not None and budget.consumed_bytes >= budget.total_limit:
                    raise PermanentJobError(
                        "Collection exceeds configured total size limit",
                        "collection_size_limit_exceeded",
                    )
                async with self.fetch_backends.require(spec.backend_key).stream(spec) as response:

                    async def cancellable_chunks() -> AsyncIterator[bytes]:
                        incoming = 0
                        asset_limit = spec.max_bytes
                        async for chunk in response.chunks:
                            context.raise_if_cancelled()
                            chunk_len = len(chunk)
                            incoming += chunk_len
                            if asset_limit is not None and incoming > asset_limit:
                                raise PermanentJobError(
                                    "Asset exceeds size limit", "asset_size_limit_exceeded"
                                )
                            await budget.add_and_check(chunk_len)
                            yield chunk

                    temporary, size_bytes, digest = await files.enter_async_context(
                        self.storage.stage_async_stream(cancellable_chunks())
                    )
                inspection = await self._inspect(temporary, kind, response.content_type)
                if self.ffmpeg is not None and convert:
                    converted = await prepare_apple_media(
                        temporary,
                        kind,
                        inspection,
                        ffmpeg=self.ffmpeg,
                        video=self.video,
                        short_edge=spec.video_quality.edge,
                        preserve_original=spec.metadata.get("preserve_original") is True,
                        storage=self.storage,
                        max_bytes=spec.max_bytes,
                    )
                    if converted is not None:
                        files.callback(converted.unlink, missing_ok=True)
                        converted_size = await asyncio.to_thread(lambda: converted.stat().st_size)
                        if converted_size > size_bytes:
                            await budget.add_and_check(converted_size - size_bytes)
                        temporary = converted
                        size_bytes = converted_size
                        digest = await asyncio.to_thread(_file_sha256, converted)
                        inspection = await self._inspect(
                            temporary, kind, "video/mp4" if kind == "video" else "audio/mpeg"
                        )

            context.raise_if_cancelled()
            async with self.sessions() as session:
                async with session.begin():
                    if request_item_id is not None and total_limit is not None:
                        # Cross-worker collection budget: lock the request item,
                        # then count committed sibling assets before finalizing.
                        item = await session.get_one(
                            DownloadRequestItemRow, request_item_id, with_for_update=True
                        )
                        # Only siblings chosen for this request consume its budget.
                        # The library may hold other resolutions of the same video.
                        selected = item.options.get("selected_assets")
                        consumed = await session.scalar(
                            select(func.coalesce(func.sum(MediaAssetRow.size_bytes), 0)).where(
                                MediaAssetRow.media_item_id.in_(
                                    select(MediaOriginRow.media_item_id).where(
                                        MediaOriginRow.request_item_id == request_item_id
                                    )
                                ),
                                MediaAssetRow.state == "available",
                                MediaAssetRow.id != asset_id,
                                MediaAssetRow.id.in_([UUID(str(a)) for a in selected])
                                if isinstance(selected, list)
                                else true(),
                            )
                        )
                        if int(consumed or 0) + size_bytes > total_limit:
                            raise PermanentJobError(
                                "Collection exceeds configured total size limit",
                                "collection_size_limit_exceeded",
                            )
                    if temporary is not None:
                        self.storage.publish(temporary, storage_key)
                    await self.media.repository.mark_asset_available(
                        session,
                        asset_id,
                        size_bytes=size_bytes,
                        sha256=digest,
                        mime_type=getattr(inspection, "mime_type", None),
                        inspection=inspection,
                    )

    async def execute(
        self, context: JobExecutionContext, payload: Mapping[str, object]
    ) -> JobResult:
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
                if item.status == DownloadItemStatus.COMPLETED.value:
                    return JobResult(True, {"request_item_id": str(item_id), "reused": True})
                if item.status in {
                    DownloadItemStatus.FAILED.value,
                    DownloadItemStatus.CANCELLED.value,
                }:
                    return JobResult(
                        False,
                        error_code="request_item_terminal",
                        error_message="Request item is already terminal",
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
                if (
                    source.adapter_key == "yandex_music"
                    and item.options.get("personal_track") is True
                ):
                    adapter = BookmarkAdapter(source.adapter_key)
                allow_operator_auth = await self.auth_allowed(
                    session, item.request_id, source.adapter_key
                )
                original_url, normalized_url, action = (
                    item.original_url,
                    item.normalized_url or item.original_url,
                    item.action,
                )

        # Network resolver executes outside any SQL transaction.
        try:
            resolved = await adapter.resolve(
                DownloadContext(
                    item_id,
                    original_url,
                    normalized_url,
                    {"video_note": "video", "document": "auto"}.get(action, action),
                    allow_operator_auth=allow_operator_auth,
                    as_document=action == DownloadAction.DOCUMENT.value,
                    video_quality=VideoQuality.stored(item.options.get("video_quality")),
                )
            )
        except Exception as exc:
            raise self.job_error(exc) from exc
        context.raise_if_cancelled()
        if action == DownloadAction.VIDEO_NOTE.value:
            # One note can use one video. Do not fetch every item in a playlist.
            clip = next((entry for entry in resolved.items if entry.media_kind == "video"), None)
            if clip is None:
                raise PermanentJobError("No video in this post", "video_missing")
            resolved = replace(resolved, content_type="single", items=[replace(clip, position=1)])

        reservations: list[tuple[FetchSpec, str, UUID, str, UUID]] = []
        consumed_bytes = 0
        total_limit = resolved.max_total_bytes
        if total_limit is None:
            total_limit = self.max_total_bytes_per_item
        # TX 2: persist graph and asset reservations only.
        async with self.sessions() as session:
            async with session.begin():
                graph = await self.media.persist_resolved_content(
                    session, resolved, item_id, source.id, transient=self.storage.telegram_only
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
                selected_ids: list[str] = []
                if action != DownloadAction.METADATA_ONLY.value:
                    for resolved_item, media_item_id in zip(
                        resolved.items, graph.media_item_ids, strict=True
                    ):
                        variant = next(
                            (value for value in resolved_item.variants if value.fetch_spec), None
                        )
                        if (
                            variant is None
                            and resolved_item.metadata.get("text_only") is True
                            and resolved.description
                        ):
                            continue
                        if variant is None or variant.fetch_spec is None:
                            raise ValueError("resolved item has no fetchable variant")
                        m_kind = (
                            "image"
                            if variant.kind in ("image", "thumbnail", "cover")
                            else ("audio" if variant.kind == "audio" else "video")
                        )
                        prefix = (
                            "transient"
                            if self.storage.telegram_only
                            else "media_storage/ym"
                            if variant.fetch_spec.backend_key == "open_audio"
                            else "assets"
                        )
                        key = f"{prefix}/{media_item_id}/{variant.fetch_spec.variant_key}"
                        asset = await self.media.repository.reserve_asset(
                            session,
                            media_item_id,
                            variant.fetch_spec.variant_key,
                            key,
                            variant.asset_role or "original",
                            variant.kind,
                            m_kind,
                        )
                        if key != asset.storage_key:
                            raise PermanentJobError(
                                "Storage mode changed during download", "storage_mode_changed"
                            )
                        selected_ids.append(str(asset.id))
                        valid_available = self._asset_file_is_valid(asset)
                        if not valid_available:
                            if asset.state == "available":
                                await self.media.repository.mark_asset_creating(session, asset.id)
                            reservations.append(
                                (variant.fetch_spec, key, asset.id, variant.kind, media_item_id)
                            )

                # Only deliver variants chosen for this request, even after other
                # requests have saved audio derivatives or covers for the same item.
                request_item = await session.get(DownloadRequestItemRow, item_id)
                if request_item is not None:
                    request_item.options = {
                        **request_item.options,
                        "selected_assets": [*selected_ids],
                        "operator_auth": resolved.auth_profile is not None
                        or any(
                            variant.fetch_spec is not None
                            and variant.fetch_spec.auth_profile is not None
                            for entry in resolved.items
                            for variant in entry.variants
                        ),
                    }
                # Persist the graph and all durable children in the same transaction.
                if self.job_service is not None and reservations:
                    request = await session.get(DownloadRequestRow, item.request_id)
                    for spec, storage_key, asset_id, kind, media_item_id in reservations:
                        child, _ = await self.job_service.enqueue(
                            session,
                            "asset_acquisition",
                            JobResourceClass.NETWORK,
                            f"asset:{item_id}:{asset_id}",
                            {
                                "request_item_id": str(item_id),
                                "asset_id": str(asset_id),
                                "storage_key": storage_key,
                                "kind": kind,
                                "spec": _spec_payload(spec),
                                "total_limit": total_limit,
                            },
                            priority=60,
                            owner_user_id=request.user_id if request else None,
                            request_id=item.request_id,
                            request_item_id=item_id,
                            media_item_id=media_item_id,
                            parent_job_id=context.job.id,
                            concurrency_key=context.job.concurrency_key,
                            max_attempts=context.job.max_attempts,
                        )
                        child_row = await session.get(JobRow, child.id)
                        if child_row is not None:
                            child_row.queue_name = context.job.queue_name

        if self.job_service is not None and reservations:
            return JobResult(True, {"request_item_id": str(item_id), "children": len(reservations)})

        # Legacy isolated handler mode remains useful for low-level media tests.
        if reservations:
            budget = AcquisitionBudget(consumed_bytes, total_limit)
            semaphore = asyncio.Semaphore(1)
            for spec, storage_key, asset_id, kind, _media_item_id in reservations:
                context.raise_if_cancelled()
                try:
                    await self.acquire_single_asset(
                        context, spec, storage_key, asset_id, kind, budget, semaphore
                    )
                except Exception as exc:
                    mapped = self.job_error(exc)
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

    def _check_collection_budget(self, total: int, limit: int | None = None) -> None:
        if limit is None:
            limit = self.max_total_bytes_per_item
        if limit is not None and total > limit:
            raise PermanentJobError(
                "Collection exceeds configured total size limit", "collection_size_limit_exceeded"
            )


class AssetAcquisitionJobHandler:
    """Execute one independently durable media-asset acquisition."""

    job_type = "asset_acquisition"

    def __init__(self, download_handler: DownloadJobHandler) -> None:
        self.download_handler = download_handler

    async def execute(
        self, context: JobExecutionContext, payload: Mapping[str, object]
    ) -> JobResult:
        try:
            asset_id = UUID(str(payload["asset_id"]))
            item_id = UUID(str(payload["request_item_id"]))
            storage_key = str(payload["storage_key"])
            kind = str(payload["kind"])
            spec = _spec_from_payload(payload["spec"])
            total_limit = (
                int(str(payload["total_limit"])) if payload.get("total_limit") is not None else None
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise PermanentJobError("Invalid asset job payload", "invalid_asset_job") from exc
        if spec.auth_profile is not None:
            request_id = context.job.request_id
            async with self.download_handler.sessions() as session:
                allowed = (
                    request_id is not None
                    and spec.source_key == spec.auth_profile.source_key
                    and await self.download_handler.auth_allowed(
                        session, request_id, spec.auth_profile.source_key
                    )
                )
            if not allowed:
                raise PermanentJobError(
                    "This user is not authorized to use the source account",
                    "source_access_auth_required",
                )
        try:
            await self.download_handler.acquire_single_asset(
                context,
                spec,
                storage_key,
                asset_id,
                kind,
                AcquisitionBudget(0, None),
                asyncio.Semaphore(1),
                request_item_id=item_id,
                total_limit=total_limit,
            )
        except Exception as exc:
            raise self.download_handler.job_error(exc) from exc
        return JobResult(True, {"asset_id": str(asset_id)})
