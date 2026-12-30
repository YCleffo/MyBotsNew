"""Telegram ingress pure contract tests using production objects and no network doubles."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from mybots.config import YoutubeSettings
from mybots.core.errors import PermanentJobError
from mybots.sources.backends.yt_dlp import YtDlpRunner
from mybots.sources.models import DownloadContext
from mybots.sources.youtube.adapter import YouTubeAdapter
from mybots.sources.youtube.format_policy import YouTubeFormatPolicy
from mybots.telegram.delivery import TelegramDeliveryAsset, TelegramDeliveryPlanner


@pytest.mark.parametrize(
    ("url", "canonical", "external_id"),
    [
        (
            "https://www.youtube.com/watch?v=jNQXAC9IVRw&list=PL123&si=x",
            "https://www.youtube.com/watch?v=jNQXAC9IVRw",
            "jNQXAC9IVRw",
        ),
        (
            "https://m.youtube.com/shorts/jNQXAC9IVRw?feature=share",
            "https://www.youtube.com/watch?v=jNQXAC9IVRw",
            "jNQXAC9IVRw",
        ),
        (
            "https://youtube.com/live/jNQXAC9IVRw",
            "https://www.youtube.com/watch?v=jNQXAC9IVRw",
            "jNQXAC9IVRw",
        ),
        (
            "https://youtu.be/jNQXAC9IVRw?si=x",
            "https://www.youtube.com/watch?v=jNQXAC9IVRw",
            "jNQXAC9IVRw",
        ),
        (
            "https://youtube.com/playlist?list=PLt5yu3-wZAlSLRHmI1qNm0wjyVNWw1pCU&utm_source=x",
            "https://www.youtube.com/playlist?list=PLt5yu3-wZAlSLRHmI1qNm0wjyVNWw1pCU",
            "PLt5yu3-wZAlSLRHmI1qNm0wjyVNWw1pCU",
        ),
    ],
)
async def test_normalization(url: str, canonical: str, external_id: str) -> None:
    adapter = YouTubeAdapter(YtDlpRunner(), YoutubeSettings())
    source = await adapter.normalize(url)
    assert source.canonical_url == canonical
    assert source.external_id == external_id


@pytest.mark.parametrize("host", ["notyoutube.com", "youtube.com.evil.example", "example.com"])
def test_host_rejection(host: str) -> None:
    adapter = YouTubeAdapter(YtDlpRunner(), YoutubeSettings())
    assert not adapter.match(f"https://{host}/watch?v=jNQXAC9IVRw")


def test_incompatible_audio_uses_document() -> None:
    plan = TelegramDeliveryPlanner().plan(
        [
            TelegramDeliveryAsset("a", 1, "audio", "audio/webm"),
        ]
    )
    assert plan.batches[0].method == "document"


def test_media_group_respects_multipart_size_budget() -> None:
    assets = [
        TelegramDeliveryAsset(str(index), index, "video", "video/mp4", size_bytes=20_000_000)
        for index in range(1, 4)
    ]
    plan = TelegramDeliveryPlanner(max_upload_bytes=49_000_000).plan(assets)
    assert [(batch.method, len(batch.assets)) for batch in plan.batches] == [
        ("media_group", 2),
        ("video", 1),
    ]


def test_direct_video_format_preferred_over_hls_at_same_resolution() -> None:
    info = {
        "formats": [
            {
                "format_id": "hls",
                "ext": "mp4",
                "vcodec": "avc1.1",
                "acodec": "none",
                "protocol": "m3u8_native",
                "height": 720,
                "tbr": 2000,
                "filesize_approx": 9_000_000,
            },
            {
                "format_id": "direct",
                "ext": "mp4",
                "vcodec": "avc1.1",
                "acodec": "none",
                "protocol": "https",
                "height": 720,
                "tbr": 1500,
                "filesize": 8_000_000,
            },
            {
                "format_id": "audio",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "mp4a.1",
                "protocol": "https",
                "filesize": 1_000_000,
            },
        ]
    }
    assert YouTubeFormatPolicy.select(info, "video", 15_000_000) == "direct+audio"


class ActiveLiveRunner(YtDlpRunner):
    async def extract(
        self,
        url: str,
        *,
        playlist_end: int | None = None,
        cookies_file: Path | None = None,
        extractors: tuple[str, ...] = (),
        allow_missing_formats: bool = False,
        public_source: str | None = None,
        flat_playlist: bool = False,
    ) -> dict[str, Any]:
        assert not flat_playlist
        return {"id": "jNQXAC9IVRw", "is_live": True}


@pytest.mark.asyncio
async def test_active_live_is_rejected_before_acquisition() -> None:
    adapter = YouTubeAdapter(ActiveLiveRunner(), YoutubeSettings())
    with pytest.raises(PermanentJobError) as raised:
        await adapter.resolve(
            DownloadContext(
                request_item_id=uuid4(),
                original_url="https://www.youtube.com/watch?v=jNQXAC9IVRw",
                normalized_url="https://www.youtube.com/watch?v=jNQXAC9IVRw",
                action="video",
            )
        )
    assert raised.value.code == "youtube_active_live_not_supported"
