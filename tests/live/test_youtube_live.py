"""Manual real YouTube network gate; excluded from mandatory offline CI."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

from mybots.config import YoutubeSettings
from mybots.media.image_probe import ImageProbe
from mybots.media.probe import MediaProbe, normalize_ffprobe
from mybots.sources.backends.yt_dlp import YtDlpFetchBackend, YtDlpRunner
from mybots.sources.models import DownloadContext
from mybots.sources.youtube.adapter import YouTubeAdapter


def require_live_test_url() -> str:
    url = os.getenv("MYBOTS_YOUTUBE_LIVE_TEST_URL")
    if not url:
        pytest.skip("MYBOTS_YOUTUBE_LIVE_TEST_URL required")
    return url


@pytest.mark.live
async def test_real_youtube_video_audio_thumbnail_and_playlist(tmp_path: Path) -> None:
    url = require_live_test_url()
    runner = YtDlpRunner()
    adapter = YouTubeAdapter(runner, YoutubeSettings(max_asset_bytes=100_000_000))
    normalized = await adapter.normalize(url)
    assert normalized.canonical_url
    for action in ("video", "audio", "image", "metadata_only"):
        content = await adapter.resolve(
            DownloadContext(
                uuid.uuid4(),
                url,
                normalized.normalized_url,
                action,
            )
        )
        assert content.external_id and len(content.items) == 1
        if action == "metadata_only":
            assert not content.items[0].variants
            continue
        spec = content.items[0].variants[0].fetch_spec
        assert spec is not None
        backend = YtDlpFetchBackend(runner)
        async with backend.stream(spec) as response:
            path = tmp_path / f"{action}.media"
            with path.open("wb") as file:
                async for chunk in response.chunks:
                    file.write(chunk)
            assert path.stat().st_size > 0
            if action == "image":
                assert ImageProbe().inspect(path, response.content_type).mime_type == "image/jpeg"
            else:
                inspection = normalize_ffprobe(
                    await MediaProbe("ffprobe").probe(path),
                    response.content_type,
                )
                assert inspection.duration_ms and inspection.duration_ms > 0

    playlist_url = os.getenv(
        "MYBOTS_YOUTUBE_LIVE_PLAYLIST_URL",
        "https://www.youtube.com/playlist?list=PLt5yu3-wZAlSLRHmI1qNm0wjyVNWw1pCU",
    )
    playlist = await adapter.resolve(
        DownloadContext(
            uuid.uuid4(),
            playlist_url,
            playlist_url,
            "metadata_only",
        )
    )
    assert playlist.content_type == "collection" and playlist.collection_kind == "playlist"
    assert playlist.items

    replay_url = os.getenv("MYBOTS_YOUTUBE_LIVE_REPLAY_URL", "https://youtube.com/live/Q6mlhFO8p7o")
    replay = await adapter.resolve(DownloadContext(uuid.uuid4(), replay_url, replay_url, "video"))
    assert replay.content_type == "single"
    assert replay.items[0].metadata["was_live"] is True
    assert replay.items[0].metadata["is_live"] is False
    replay_spec = replay.items[0].variants[0].fetch_spec
    assert replay_spec is not None
    async with YtDlpFetchBackend(runner).stream(replay_spec) as response:
        replay_path = tmp_path / "replay.mp4"
        with replay_path.open("wb") as file:
            async for chunk in response.chunks:
                file.write(chunk)
        inspection = normalize_ffprobe(
            await MediaProbe("ffprobe").probe(replay_path), response.content_type
        )
        assert inspection.duration_ms and inspection.duration_ms > 0
