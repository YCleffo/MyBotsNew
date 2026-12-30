"""Audio derivation job handler extracting audio tracks from persisted media items."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from uuid import UUID, uuid4

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.db.models.media import MediaAssetRow
from mybots.jobs.models import JobExecutionContext, JobResult
from mybots.media.probe import LOCAL_FORMATS, MediaProbe, normalize_ffprobe
from mybots.media.service import MediaService
from mybots.storage.service import StorageService

log = structlog.get_logger(__name__)


class AudioDerivationJobHandler:
    job_type = "audio_derivation"

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        storage: StorageService,
        media: MediaService,
        ffmpeg_bin: str = "ffmpeg",
        media_probe: MediaProbe | None = None,
    ) -> None:
        self.sessions = session_factory
        self.storage = storage
        self.media = media
        self.ffmpeg_bin = ffmpeg_bin
        self.media_probe = media_probe or MediaProbe()

    async def execute(
        self, context: JobExecutionContext, payload: Mapping[str, object]
    ) -> JobResult:
        context.raise_if_cancelled()
        raw_item_id = payload.get("media_item_id")
        if not raw_item_id:
            raise PermanentJobError("Missing media_item_id for audio derivation", "invalid_payload")
        media_item_id = UUID(str(raw_item_id))
        quality_profile = str(payload.get("quality_profile", "standard"))
        if quality_profile != "standard":
            raise PermanentJobError("Unsupported audio quality profile", "invalid_audio_quality")

        # Step 1: Check if an available audio asset already exists
        async with self.sessions() as session:
            async with session.begin():
                existing_audio = (
                    (
                        await session.execute(
                            select(MediaAssetRow).where(
                                MediaAssetRow.media_item_id == media_item_id,
                                MediaAssetRow.media_kind == "audio",
                                MediaAssetRow.state == "available",
                            )
                        )
                    )
                    .scalars()
                    .first()
                )

        if existing_audio is not None:
            return JobResult(True, {"asset_id": str(existing_audio.id), "reused": True})

        # Step 2: Find source video asset
        async with self.sessions() as session:
            async with session.begin():
                source_asset = (
                    (
                        await session.execute(
                            select(MediaAssetRow).where(
                                MediaAssetRow.media_item_id == media_item_id,
                                MediaAssetRow.media_kind == "video",
                                MediaAssetRow.state == "available",
                            )
                        )
                    )
                    .scalars()
                    .first()
                )

        if source_asset is None:
            raise PermanentJobError(
                "No source media asset available to derive audio from",
                "source_asset_missing",
            )

        source_path = self.storage.resolve_path(source_asset.storage_key)
        if not source_path.is_file():
            raise RetryableJobError(
                "Source asset file is temporarily unavailable",
                "source_file_missing",
            )

        context.raise_if_cancelled()

        # Step 3: Run FFmpeg extraction
        target_dir = self.storage.temp_root
        target_dir.mkdir(parents=True, exist_ok=True)
        temp_audio_file = target_dir / f"derived_{uuid4().hex}.m4a"

        cmd = [
            self.ffmpeg_bin,
            "-y",
            "-protocol_whitelist",
            "file",
            "-format_whitelist",
            LOCAL_FORMATS,
            "-i",
            str(source_path),
            "-vn",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(temp_audio_file),
        ]

        try:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                _stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=900)
            except (asyncio.CancelledError, TimeoutError):
                process.kill()
                await process.wait()
                raise
            if process.returncode != 0:
                err_msg = stderr.decode(errors="replace")[:500]
                raise PermanentJobError(
                    f"FFmpeg audio extraction failed: {err_msg}",
                    "ffmpeg_extraction_failed",
                )
        except FileNotFoundError as exc:
            raise PermanentJobError(
                f"FFmpeg binary not found: {self.ffmpeg_bin}", "ffmpeg_missing"
            ) from exc
        except BaseException:
            temp_audio_file.unlink(missing_ok=True)
            raise

        context.raise_if_cancelled()

        # Step 4: Probe and store asset
        try:
            raw_probe = await self.media_probe.probe(temp_audio_file)
            inspection = normalize_ffprobe(raw_probe, "audio/mp4")
            dest_key = f"assets/{media_item_id}/audio_{quality_profile}.m4a"
            stored = await asyncio.to_thread(self.storage.finalize, temp_audio_file, dest_key)
        finally:
            if temp_audio_file.is_file():
                temp_audio_file.unlink(missing_ok=True)

        # Step 5: Persist asset row
        variant_key = f"audio:{quality_profile}"
        async with self.sessions() as session:
            async with session.begin():
                asset_row = await self.media.repository.reserve_asset(
                    session,
                    media_item_id,
                    variant_key,
                    dest_key,
                    asset_role="audio",
                    kind="audio",
                    media_kind="audio",
                )
                await self.media.repository.mark_asset_available(
                    session,
                    asset_row.id,
                    size_bytes=stored.size_bytes,
                    sha256=stored.sha256,
                    mime_type="audio/mp4",
                    inspection=inspection,
                )

        return JobResult(True, {"asset_id": str(asset_row.id), "derived": True})
