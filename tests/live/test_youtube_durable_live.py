"""Real network, real yt-dlp, real PostgreSQL and existing durable worker."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from sqlalchemy import func, select

from mybots.bootstrap import Runtime
from mybots.config import load_settings
from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.jobs import JobRow
from mybots.db.models.media import MediaAssetRow, MediaItemRow, MediaOriginRow
from mybots.db.repositories.users import UserRepositoryImpl
from mybots.downloads.models import DownloadAction, DownloadRequestCreateInput


@pytest.mark.live
@pytest.mark.integration
async def test_real_youtube_durable_download_and_reuse(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    database_url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    video_url = os.getenv("MYBOTS_YOUTUBE_LIVE_TEST_URL")
    if not database_url or not video_url:
        pytest.skip("MYBOTS_TEST_DATABASE_URL and MYBOTS_YOUTUBE_LIVE_TEST_URL required")
    parsed = urlsplit(database_url)
    monkeypatch.setenv("POSTGRES_HOST", parsed.hostname or "")
    monkeypatch.setenv("POSTGRES_PORT", str(parsed.port or 5432))
    monkeypatch.setenv("POSTGRES_USER", parsed.username or "")
    monkeypatch.setenv("POSTGRES_PASSWORD", parsed.password or "")
    monkeypatch.setenv("POSTGRES_DB", parsed.path.lstrip("/"))
    media_root = Path(os.getenv("MYBOTS_YOUTUBE_LIVE_MEDIA_ROOT", str(tmp_path / "media")))
    monkeypatch.setenv("MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MEDIA_TEMP_ROOT", str(media_root.parent / "tmp"))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    load_settings.cache_clear()
    runtime = await Runtime.create()

    async def submit(url: str, action: DownloadAction) -> DownloadRequestRow:
        async with runtime.session_factory() as session:
            async with session.begin():
                user = await UserRepositoryImpl().create_user(session)
                result = await runtime.download_service.create_request(
                    session,
                    DownloadRequestCreateInput(
                        user_id=user.id,
                        raw_input=url,
                        requested_action=action,
                    ),
                )
                request_id = result.request.id
        for _ in range(300):
            async with runtime.session_factory() as session:
                request = await session.get(DownloadRequestRow, request_id)
                assert request is not None
                if request.status in {"completed", "failed", "partially_completed"}:
                    if request.status != "completed":
                        job = (
                            await session.execute(
                                select(JobRow).where(
                                    JobRow.request_id == request_id, JobRow.type == "download"
                                )
                            )
                        ).scalar_one()
                        pytest.fail(f"durable job failed: {job.last_error_code}")
                    return request
            await asyncio.sleep(0.5)
        pytest.fail("real YouTube durable job did not finish within 150 seconds")

    try:
        first = await submit(video_url, DownloadAction.VIDEO)
        async with runtime.session_factory() as session:
            item = (
                await session.execute(
                    select(DownloadRequestItemRow).where(
                        DownloadRequestItemRow.request_id == first.id
                    )
                )
            ).scalar_one()
            origin = (
                await session.execute(
                    select(MediaOriginRow).where(MediaOriginRow.request_item_id == item.id)
                )
            ).scalar_one()
            media = await session.get_one(MediaItemRow, origin.media_item_id)
            video_asset = (
                await session.execute(
                    select(MediaAssetRow).where(
                        MediaAssetRow.media_item_id == media.id,
                        MediaAssetRow.variant_key == "youtube_video",
                    )
                )
            ).scalar_one()
            matched_source = runtime.source_registry.match_url(video_url)
            assert matched_source is not None
            assert matched_source.key == "youtube"
            first_media_id = media.id
            first_asset_id = video_asset.id
            first_storage_key = video_asset.storage_key

        second = await submit(video_url, DownloadAction.VIDEO)
        async with runtime.session_factory() as session:
            item = (
                await session.execute(
                    select(DownloadRequestItemRow).where(
                        DownloadRequestItemRow.request_id == second.id
                    )
                )
            ).scalar_one()
            origin = (
                await session.execute(
                    select(MediaOriginRow).where(MediaOriginRow.request_item_id == item.id)
                )
            ).scalar_one()
            assert origin.media_item_id == first_media_id
            assets = (
                (
                    await session.execute(
                        select(MediaAssetRow).where(
                            MediaAssetRow.media_item_id == first_media_id,
                            MediaAssetRow.variant_key == "youtube_video",
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(assets) == 1 and assets[0].id == first_asset_id

        runtime.settings.media.root.joinpath(first_storage_key).unlink()
        await submit(video_url, DownloadAction.VIDEO)
        async with runtime.session_factory() as session:
            recovered = await session.get_one(MediaAssetRow, first_asset_id)
            assert recovered.state == "available"
            assert runtime.settings.media.root.joinpath(first_storage_key).is_file()

        await submit(video_url, DownloadAction.AUDIO)
        async with runtime.session_factory() as session:
            audio = (
                await session.execute(
                    select(MediaAssetRow).where(
                        MediaAssetRow.media_item_id == first_media_id,
                        MediaAssetRow.variant_key == "youtube_audio",
                    )
                )
            ).scalar_one()
            assert audio.state == "available" and audio.size_bytes and audio.size_bytes > 0

        playlist_url = os.getenv(
            "MYBOTS_YOUTUBE_LIVE_PLAYLIST_URL",
            "https://www.youtube.com/playlist?list=PLt5yu3-wZAlSLRHmI1qNm0wjyVNWw1pCU",
        )
        await submit(playlist_url, DownloadAction.METADATA_ONLY)

        shorts_url = os.getenv(
            "MYBOTS_YOUTUBE_LIVE_SHORTS_URL",
            "https://www.youtube.com/shorts/18NGQq7p3LY",
        )
        shorts_requests = await asyncio.gather(
            submit(shorts_url, DownloadAction.VIDEO),
            submit(shorts_url, DownloadAction.VIDEO),
        )
        async with runtime.session_factory() as session:
            shorts_items = (
                (
                    await session.execute(
                        select(DownloadRequestItemRow).where(
                            DownloadRequestItemRow.request_id.in_(
                                [request.id for request in shorts_requests]
                            )
                        )
                    )
                )
                .scalars()
                .all()
            )
            shorts_origins = (
                (
                    await session.execute(
                        select(MediaOriginRow).where(
                            MediaOriginRow.request_item_id.in_([item.id for item in shorts_items])
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(shorts_origins) == 2
            assert shorts_origins[0].media_item_id == shorts_origins[1].media_item_id
            canonical_count = await session.scalar(
                select(func.count())
                .select_from(MediaItemRow)
                .where(
                    MediaItemRow.id == shorts_origins[0].media_item_id,
                )
            )
            assert canonical_count == 1
    finally:
        await runtime.close()
        load_settings.cache_clear()
