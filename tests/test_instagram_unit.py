from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.media.ffmpeg import FfmpegRunner
from mybots.sources.access.models import (
    AuthProfileRef,
    SourceAccessFailure,
    SourceAccessFailureKind,
    SourceAuthPolicy,
)
from mybots.sources.access.service import SourceAccessService
from mybots.sources.backends.yt_dlp import YtDlpExecutionError, YtDlpRunner, YtDlpTimeoutError
from mybots.sources.instagram.adapter import InstagramAdapter
from mybots.sources.instagram.extractor import InstagramExtractor, choose_media, classify_error
from mybots.sources.instagram.fetch import InstagramFetchBackend
from mybots.sources.models import DownloadContext, MediaVariant
from mybots.storage.http import SafeHttpClient, UnsafeDestinationError

POST = "https://www.instagram.com/p/Example01/"
REEL = "https://www.instagram.com/reel/Example01/"
STORY = "https://www.instagram.com/stories/example/123456/"
CDN = "https://scontent.cdninstagram.com"


class PublicResolver:
    def resolve(self, hostname: str, port: int) -> list[str]:
        return ["8.8.8.8"]


class FixtureRunner(YtDlpRunner):
    def __init__(self, *responses: dict[str, Any] | Exception) -> None:
        super().__init__()
        self.responses = iter(responses)
        self.calls: list[tuple[str, Path | None, tuple[str, ...], bool]] = []

    async def extract(
        self,
        url: str,
        *,
        playlist_end: int | None = None,
        cookies_file: Path | None = None,
        extractors: tuple[str, ...] = (),
        allow_missing_formats: bool = False,
    ) -> dict[str, Any]:
        self.calls.append((url, cookies_file, extractors, allow_missing_formats))
        result = next(self.responses)
        if isinstance(result, Exception):
            raise result
        return result


def photo(identifier: str, path: str = "photo") -> dict[str, Any]:
    return {
        "id": identifier,
        "formats": [],
        "thumbnails": [
            {"url": f"{CDN}/{path}.jpg?signature=old", "width": 1080, "height": 1440},
            {"url": f"{CDN}/{path}-small.jpg", "width": 150, "height": 150},
        ],
    }


def video(identifier: str, *, acodec: str = "aac") -> dict[str, Any]:
    return {
        "id": identifier,
        "duration": 3.5,
        "formats": [
            {"url": f"{CDN}/clip.mp4", "ext": "mp4", "height": 1080, "acodec": acodec},
            {"url": f"{CDN}/clip-low.mp4", "ext": "mp4", "height": 360, "acodec": acodec},
        ],
    }


def context(url: str, *, action: str = "auto", allow_auth: bool = False) -> DownloadContext:
    return DownloadContext(uuid4(), url, url, action, allow_instagram_auth=allow_auth)


@pytest.mark.parametrize(
    ("url", "canonical"),
    [
        ("https://instagram.com/example/reels/Example01?igsh=unused#x", REEL),
        ("http://instagr.am/p/Example01/embed/", POST),
        ("https://m.instagram.com/stories/Example/123456/?utm_source=x", STORY),
        (
            "https://www.instagram.com/share/reel/BAcdef?igsh=unused",
            "https://www.instagram.com/share/reel/BAcdef/",
        ),
    ],
)
async def test_instagram_url_normalization(url: str, canonical: str) -> None:
    adapter = InstagramAdapter(InstagramExtractor(FixtureRunner()), SafeHttpClient())
    assert adapter.match(url)
    assert (await adapter.normalize(url)).normalized_url == canonical


@pytest.mark.parametrize(
    "url",
    [
        "https://www.instagram.com.invalid/p/Example01/",
        "https://instagram.com@bad.example/p/Example01/",
        "https://bad.example/instagram.com/p/Example01/",
        "https://instagram.com:8080/p/Example01/",
        "https://instagram.com/p/%2Fetc/",
        "https://instagram.com/reels/audio/123456/",
        "https://instagram.com/stories/example/",
    ],
)
def test_instagram_rejects_unsupported_url(url: str) -> None:
    assert not InstagramAdapter(InstagramExtractor(FixtureRunner()), SafeHttpClient()).match(url)


@pytest.mark.parametrize(
    ("url", "info", "kind"),
    [
        (REEL, video("ig-reel"), "video"),
        (POST, video("ig-post"), "video"),
        (POST, photo("ig-photo"), "image"),
    ],
)
async def test_instagram_single_media(url: str, info: dict[str, Any], kind: str) -> None:
    runner = FixtureRunner(info)
    resolved = await InstagramAdapter(InstagramExtractor(runner), SafeHttpClient()).resolve(
        context(url)
    )
    assert resolved.content_type == "single"
    assert resolved.canonical_url == url
    assert resolved.author is None and resolved.description is None
    assert resolved.items[0].media_kind == kind
    assert resolved.items[0].position == 1
    assert runner.calls == [(url, None, ("instagram",), True)]
    spec = resolved.items[0].variants[0].fetch_spec
    assert spec is not None and spec.locator == url
    assert "cdninstagram" not in str(spec)
    assert "signature" not in str(spec)


async def test_instagram_mixed_collection_uses_stable_item_ids() -> None:
    runner = FixtureRunner(
        {
            "_type": "playlist",
            "entries": [photo("a"), video("b"), photo("c")],
            "description": "Carousel caption",
            "channel": "author",
        },
        {"_type": "playlist", "entries": [photo("c", "fresh"), photo("a"), video("b")]},
    )
    requests: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        assert "Cookie" not in request.headers
        return httpx.Response(200, content=b"image", headers={"content-type": "image/jpeg"})

    http = SafeHttpClient(resolver=PublicResolver(), transport=httpx.MockTransport(respond))
    extractor = InstagramExtractor(runner)
    resolved = await InstagramAdapter(extractor, http).resolve(context(POST))
    assert resolved.collection_kind == "carousel"
    assert resolved.description == "Carousel caption" and resolved.author == "author"
    assert [(item.position, item.external_id, item.media_kind) for item in resolved.items] == [
        (1, "a", "image"),
        (2, "b", "video"),
        (3, "c", "image"),
    ]
    spec = resolved.items[2].variants[0].fetch_spec
    assert spec is not None
    async with InstagramFetchBackend(extractor, http, FfmpegRunner()).stream(spec) as response:
        assert response.url == POST
        assert b"".join([chunk async for chunk in response.chunks]) == b"image"
    assert requests == ["/fresh.jpg"]


async def test_instagram_share_follows_only_approved_redirects() -> None:
    share = "https://www.instagram.com/share/reel/BAcdef/"
    visited: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        visited.append(str(request.url))
        location = REEL + "?igsh=tracking"
        return (
            httpx.Response(302, headers={"location": location})
            if str(request.url) == share
            else httpx.Response(200)
        )

    client = SafeHttpClient(resolver=PublicResolver(), transport=httpx.MockTransport(respond))
    runner = FixtureRunner(video("ig-reel"))
    result = await InstagramAdapter(InstagramExtractor(runner), client).resolve(context(share))
    assert result.canonical_url == REEL and runner.calls[0][0] == REEL
    assert len(visited) == 2

    def unsafe(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "www.instagram.com"
        return httpx.Response(302, headers={"location": "https://bad.example/p/Example01/"})

    blocked = SafeHttpClient(resolver=PublicResolver(), transport=httpx.MockTransport(unsafe))
    with pytest.raises(PermanentJobError, match="share link is unavailable"):
        await InstagramAdapter(InstagramExtractor(FixtureRunner()), blocked).resolve(context(share))


@pytest.mark.parametrize(
    ("message", "kind", "retryable"),
    [
        ("Login required", SourceAccessFailureKind.AUTH_REQUIRED, False),
        (
            "The webpage request was redirected to the login page. You have exceeded the rate-limit for accessing posts anonymously",
            SourceAccessFailureKind.AUTH_REQUIRED,
            False,
        ),
        ("This is a private post", SourceAccessFailureKind.PRIVATE_OR_RESTRICTED, False),
        ("HTTP Error 404: Not Found", SourceAccessFailureKind.NOT_FOUND, False),
        ("HTTP Error 429: Too Many Requests", SourceAccessFailureKind.RATE_LIMITED, True),
        ("HTTPS connection timed out", SourceAccessFailureKind.NETWORK, True),
        ("challenge_required", SourceAccessFailureKind.CHALLENGE_REQUIRED, False),
    ],
)
async def test_instagram_extraction_failure(
    message: str, kind: SourceAccessFailureKind, retryable: bool
) -> None:
    runner = FixtureRunner(YtDlpExecutionError("failed", 1, message + " SECRET"))
    adapter = InstagramAdapter(InstagramExtractor(runner), SafeHttpClient())
    with pytest.raises(SourceAccessFailure) as raised:
        await adapter.resolve(context(POST))
    assert raised.value.kind == kind and raised.value.retryable is retryable
    assert "SECRET" not in str(raised.value)


async def test_instagram_story_requires_operator_session() -> None:
    runner = FixtureRunner()
    adapter = InstagramAdapter(InstagramExtractor(runner), SafeHttpClient())
    with pytest.raises(SourceAccessFailure) as raised:
        await adapter.resolve(context(STORY))
    assert raised.value.kind == SourceAccessFailureKind.AUTH_REQUIRED
    assert runner.calls == []


async def test_instagram_story_passes_only_an_opaque_session_reference_to_fetch() -> None:
    runner = FixtureRunner(video("123456"))
    profile = AuthProfileRef("instagram", "profile-ref")
    cookie = Path("private-operator-session")
    pool = AsyncMock(spec=SourceAccessService)

    async def execute(
        source_key: str,
        policy: SourceAuthPolicy,
        operation: Any,
        *,
        preferred_profile_id: str | None = None,
        persist_source_cooldown: bool = False,
    ) -> tuple[dict[str, Any], AuthProfileRef]:
        assert source_key == "instagram"
        assert policy == SourceAuthPolicy.COOKIE_POOL_ONLY
        assert persist_source_cooldown
        return await operation(cookie), profile

    pool.execute_access.side_effect = execute
    adapter = InstagramAdapter(InstagramExtractor(runner, pool), SafeHttpClient())
    with pytest.raises(SourceAccessFailure):
        await adapter.resolve(context(STORY))
    pool.execute_access.assert_not_awaited()
    content = await adapter.resolve(context(STORY, allow_auth=True))
    assert runner.calls == [(STORY, cookie, ("instagram:story",), True)]
    spec = content.items[0].variants[0].fetch_spec
    assert spec is not None and spec.auth_profile == profile
    assert str(cookie) not in str(spec)


def test_instagram_silent_video_and_split_formats() -> None:
    silent = video("a", acodec="none")
    assert choose_media(silent, "reel", "video") is not None
    assert choose_media(silent, "reel", "audio") is None
    silent["formats"].append({"url": f"{CDN}/sound.m4a", "vcodec": "none", "acodec": "aac"})
    choice = choose_media(silent, "reel", "video")
    assert choice is not None and choice.audio_url == f"{CDN}/sound.m4a"
    assert classify_error(YtDlpTimeoutError(2)).args == ("Instagram connection failed",)


@pytest.mark.parametrize("status", [403, 404, 429, 302])
async def test_instagram_asset_failure(status: int) -> None:
    runner = FixtureRunner(photo("id"), photo("id", "refresh"))

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "scontent.cdninstagram.com"
        return httpx.Response(status, headers={"location": "http://127.0.0.1/"})

    http = SafeHttpClient(resolver=PublicResolver(), transport=httpx.MockTransport(respond))
    extractor = InstagramExtractor(runner)
    result = await InstagramAdapter(extractor, http).resolve(context(POST))
    variant: MediaVariant = result.items[0].variants[0]
    assert variant.fetch_spec is not None
    error = {
        403: RetryableJobError,
        404: PermanentJobError,
        429: RetryableJobError,
        302: UnsafeDestinationError,
    }[status]
    with pytest.raises(error):
        async with InstagramFetchBackend(extractor, http, FfmpegRunner()).stream(
            variant.fetch_spec
        ):
            pytest.fail("Unexpected media stream")
