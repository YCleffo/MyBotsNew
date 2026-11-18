"""Optional anonymous Instagram smoke using the same resolver and fetch backend as MyBots."""

import os
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from mybots.media.ffmpeg import FfmpegRunner
from mybots.media.image_probe import ImageProbe
from mybots.media.probe import MediaProbe, normalize_ffprobe
from mybots.sources.backends.yt_dlp import YtDlpRunner
from mybots.sources.instagram.adapter import InstagramAdapter
from mybots.sources.instagram.extractor import InstagramExtractor
from mybots.sources.instagram.fetch import InstagramFetchBackend
from mybots.sources.models import DownloadContext
from mybots.storage.http import SafeHttpClient


@pytest.mark.live
async def test_instagram_anonymous_resolve_and_fetch(tmp_path: Path) -> None:
    url = os.getenv("MYBOTS_INSTAGRAM_LIVE_TEST_URL")
    if not url:
        pytest.skip("Set MYBOTS_INSTAGRAM_LIVE_TEST_URL to a small public Instagram post")
    extractor = InstagramExtractor(YtDlpRunner(metadata_timeout=35))
    http = SafeHttpClient()
    adapter = InstagramAdapter(extractor, http)
    backend = InstagramFetchBackend(extractor, http, FfmpegRunner())
    normalized = await adapter.normalize(url)
    content = await adapter.resolve(
        DownloadContext(uuid4(), url, normalized.normalized_url, "auto")
    )
    for item in content.items:
        spec = item.variants[0].fetch_spec
        assert spec is not None
        path = tmp_path / f"asset-{item.position}"
        async with backend.stream(replace(spec, max_bytes=32 * 1024 * 1024)) as response:
            with path.open("wb") as out:
                async for chunk in response.chunks:
                    out.write(chunk)
            if item.media_kind == "image":
                assert ImageProbe().inspect(path, response.content_type).width
            else:
                assert normalize_ffprobe(
                    await MediaProbe().probe(path), response.content_type
                ).video_codec
