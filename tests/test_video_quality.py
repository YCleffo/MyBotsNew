"""Public video presets, URL boundaries, stream selection and cache separation."""

from __future__ import annotations

import pytest

from mybots.core.errors import PermanentJobError
from mybots.downloads.quality import VideoQuality
from mybots.sources.fetch import FetchSpec
from mybots.sources.instagram.extractor import choose_media
from mybots.sources.youtube.format_policy import YouTubeFormatPolicy
from mybots.telegram.commands import split_quality, tagged_action
from tests.test_instagram_unit import CDN, video

URL = "https://example.test/@s/video?q=h&mode=max"


@pytest.mark.parametrize(
    ("tail", "preset"),
    [
        ("", VideoQuality.MEDIUM),
        (" m", VideoQuality.MEDIUM),
        (" @medium", VideoQuality.MEDIUM),
        (" @s", VideoQuality.SMALL),
        (" SMALL", VideoQuality.SMALL),
        (" @FAST", VideoQuality.SMALL),
        (" fast", VideoQuality.SMALL),
        (" @h", VideoQuality.HIGH),
        (" HiGh", VideoQuality.HIGH),
        (" @max", VideoQuality.MAX),
        (" max", VideoQuality.MAX),
    ],
)
def test_suffix(tail: str, preset: VideoQuality) -> None:
    assert split_quality(URL + tail) == (URL, preset)
    text, quality = split_quality(f"{URL}{tail} @file")
    assert quality == preset and text == URL + " @file" and tagged_action(text) == "document"


def test_message_quality_scope() -> None:
    assert split_quality("artist Max") == ("artist Max", VideoQuality.MEDIUM)
    assert split_quality(f"{URL}\n{URL} @h high") == (f"{URL} {URL}", VideoQuality.HIGH)
    assert split_quality(f"{URL} @s 0:15 20") == (f"{URL} 0:15 20", VideoQuality.SMALL)
    with pytest.raises(ValueError):
        split_quality(f"{URL} @max @fast")


def test_variant_keys_and_legacy_jobs() -> None:
    spec = FetchSpec("safe_http", URL, "video.mp4")
    assert spec.video_quality == VideoQuality.MAX
    variants = [spec.with_video_quality("video", quality) for quality in VideoQuality]
    assert len({v.variant_key for v in variants}) == len(VideoQuality)
    assert all(v.variant_key.endswith(".mp4") for v in variants)
    assert variants[-1].variant_key == spec.variant_key
    assert spec.with_video_quality("audio", VideoQuality.SMALL) is spec
    assert spec.with_video_quality("image", VideoQuality.HIGH) is spec


def test_youtube_portrait_prefers_native_muxed_mp4_and_limits_combined_size() -> None:
    base = {"vcodec": "avc1.1", "acodec": "mp4a", "ext": "mp4", "protocol": "https"}
    formats = [
        dict(base, format_id="low", width=360, height=640, filesize=10),
        dict(base, format_id="mux", width=720, height=1280),
        dict(base, format_id="hd", width=720, height=1280, acodec="none", filesize=25),
        dict(base, format_id="full", width=1080, height=1920, acodec="none", filesize=46),
        dict(base, format_id="ultra", width=2160, height=3840, acodec="none", filesize=90),
        dict(base, format_id="sound", vcodec="none", ext="m4a", filesize=5),
    ]
    info = {"formats": formats}
    select = YouTubeFormatPolicy.select
    assert select(info, "video", 100) == "mux"
    assert select(info, "video", 100, VideoQuality.SMALL) == "low"
    assert select(info, "video", 100, VideoQuality.HIGH) == "full+sound"
    assert select(info, "video", 100, VideoQuality.MAX) == "ultra+sound"
    assert select(info, "video", 50, VideoQuality.HIGH) == "mux"
    assert select(info, "audio", 100) == "sound"
    with pytest.raises(PermanentJobError):
        select({"formats": formats[3:]}, "video", 50)


def test_instagram_missing_native_small_picks_nearest_and_keeps_sound() -> None:
    info = video("example")
    info["formats"][1].update(height=540, acodec="none")
    choice = choose_media(info, "reel", "video", VideoQuality.SMALL)
    assert choice and choice.url == f"{CDN}/clip.mp4"
    info["formats"].append({"url": f"{CDN}/a.m4a", "vcodec": "none", "acodec": "aac"})
    choice = choose_media(info, "reel", "video", VideoQuality.SMALL)
    assert choice and choice.url == f"{CDN}/clip-low.mp4" and choice.audio_url == f"{CDN}/a.m4a"
