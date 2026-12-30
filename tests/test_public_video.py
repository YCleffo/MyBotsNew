"""Public URL catalog, anonymous acquisition and ordered Threads media."""

from __future__ import annotations

import importlib
import io
import json
import sys
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest

from mybots.core.errors import PermanentJobError
from mybots.media.ffmpeg import FfmpegRunner
from mybots.sources.access.models import (
    SourceAccessFailure,
    SourceAccessFailureKind,
    SourceAuthPolicy,
)
from mybots.sources.access.service import SourceAccessService
from mybots.sources.backends.yt_dlp import YtDlpExecutionError, YtDlpRunner
from mybots.sources.models import DownloadContext
from mybots.sources.public_video import (
    PUBLIC_VIDEO_SOURCES,
    PublicVideoAdapter,
    PublicVideoFetchBackend,
    PublicVideoResolver,
)
from mybots.sources.public_video.catalog import SITES, parse_url
from mybots.sources.public_video.threads import parse_post
from mybots.sources.public_video.worker import guard, main
from mybots.storage.http import SafeHttpClient, UnsafeDestinationError

TWEET = "https://x.com/i/status/123456"
THREAD = "https://www.threads.com/@demo/post/Post_12"
PUBLIC = {
    "vk": "https://vkvideo.ru/clip-12_23",
    "tiktok": "https://www.tiktok.com/@demo/video/12345678",
    "twitter": "https://twitter.com/demo/status/123456",
    "rutube": "https://rutube.ru/video/a2c3e45fa2c3e45fa2c3e45fa2c3e45f/",
    "vimeo": "https://player.vimeo.com/video/123456",
    "twitch": "https://twitch.tv/videos/12345",
    "reddit": "https://redd.it/abcde",
    "facebook": "https://www.facebook.com/reel/12345678",
    "dailymotion": "https://dai.ly/x2345",
    "ok": "https://ok.ru/video/123456",
    "threads": THREAD,
    "pinterest": "https://www.pinterest.com/pin/123456/",
    "bilibili": "https://bilibili.com/video/BVabcdefghij",
    "likee": "https://likee.video/@abc/video/3679",
}


class PublicDNS:
    def resolve(self, hostname: str, port: int) -> list[str]:
        return ["8.8.8.8"]


class Runner(YtDlpRunner):
    def __init__(self, result: dict[str, object] | Exception) -> None:
        super().__init__()
        self.result = result
        self.calls: list[tuple[str, str | None]] = []

    async def extract(self, url: str, **kwargs: Any) -> dict[str, Any]:
        assert not kwargs.get("cookies_file")
        self.calls.append((url, kwargs.get("public_source")))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    async def download(self, url: str, **kwargs: Any) -> Path:
        assert kwargs.get("public_item") == (2, "v_2")
        assert kwargs.get("public_source") == "twitter"
        assert not kwargs.get("cookies_file")
        file = Path(kwargs["output_dir"]) / "video.mp4"
        file.write_bytes(b"public-video")
        return file


def context(url: str, action: str = "auto") -> DownloadContext:
    return DownloadContext(uuid4(), url, url, action)


def resolver(
    runner: YtDlpRunner | None = None,
    transport: httpx.MockTransport | None = None,
    access: SourceAccessService | None = None,
) -> PublicVideoResolver:
    return PublicVideoResolver(
        runner or Runner({}),
        SafeHttpClient(resolver=PublicDNS(), transport=transport),
        max_asset_bytes=4096,
        max_total_bytes=8192,
        access_service=access,
    )


async def test_routes_cover_catalog_without_overlap() -> None:
    assert PUBLIC_VIDEO_SOURCES.keys() == PUBLIC.keys()
    hosts = [host for site in SITES.values() for host in site.hosts.split()]
    assert len(set(hosts)) == len(hosts)
    adapters = {key: PublicVideoAdapter(key, resolver()) for key in PUBLIC}
    for key, url in PUBLIC.items():
        assert [name for name, adapter in adapters.items() if adapter.match(url)] == [key]
        result = await adapters[key].normalize(url + "?utm=unused#other")
        assert result.adapter_key == key and "unused" not in result.normalized_url
        assert await adapters[key].normalize(result.normalized_url) == result
    assert parse_url(PUBLIC["twitter"]).url == TWEET
    assert parse_url("https://vk.com/feed?z=video-45_89%2Fabc").url == "https://vk.com/video-45_89"
    assert (
        parse_url("https://www.twitch.tv/demo/clip/AbcDEF").url == "https://clips.twitch.tv/AbcDEF"
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://vk.com.example.com/video-1_3",
        "https://x.com:443/i/status/34",
        "https://name:pass@twitch.tv/videos/123",
        "https://www.tiktok.com/@demo/live",
        "https://www.threads.net/@demo",
        "https://twitch.tv/stream",
        "file:///tmp/path",
        "https://www.instagram.com/p/abc123/",
        "https://vimeo.com/999/hidden",
        "https://www.youtube.com/watch?v=12345",
        "https://www.vimeo.com\\@example.com/123",
    ],
)
def test_unknown_profiles_private_links_and_live_routes_are_not_claimed(url: str) -> None:
    with pytest.raises(ValueError):
        parse_url(url)


@pytest.mark.parametrize(
    ("key", "host"),
    [
        ("twitch", "d1ndex63qxojbr.cloudfront.net"),
        ("bilibili", "upos-hz-mirrorakam.akamaized.net"),
    ],
)
def test_shared_cdn_only_allows_the_exact_source_distribution(key: str, host: str) -> None:
    guard(SITES[key], "socket.getaddrinfo", (host, 443))
    for other in (f"another.{host}", "another." + host.split(".", 1)[1], f"{host}.invalid"):
        with pytest.raises(PermissionError):
            guard(SITES[key], "socket.getaddrinfo", (other, 443))
    with pytest.raises(PermissionError):
        guard(SITES[key], "socket.getaddrinfo", (host, 80))
    with pytest.raises(PermissionError):
        guard(SITES["vk"], "socket.getaddrinfo", (host, 443))


def test_worker_only_allows_service_and_public_https_media() -> None:
    site = SITES["twitter"]
    guard(site, "socket.getaddrinfo", (b"video.twimg.com", 443))
    guard(site, "socket.connect", (None, ("8.8.8.8", 443)))
    with pytest.raises(PermissionError):
        guard(site, "socket.getaddrinfo", ("video.twimg.com.invalid", 443))
    with pytest.raises(PermissionError):
        guard(site, "socket.connect", (None, ("127.0.0.1", 443)))
    with pytest.raises(PermissionError):
        guard(site, "subprocess.Popen", ("ffmpeg", ["ffmpeg", "-i", "https://example.org"]))


class OfflineCLI(YtDlpRunner):
    """Exercise the production argument builder and installed extractor without networking."""

    async def _run(self, args: list[str], **kwargs: Any) -> bytes:
        argv = ["worker", kwargs["public_source"], "--no-config", "--no-cache-dir", *args]
        output = io.StringIO()
        # Do not permanently install the worker's process-wide audit hook into pytest.
        with (
            patch.object(sys, "argv", argv),
            patch.object(sys, "addaudithook"),
            patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS")),
            patch("socket.socket.connect", side_effect=AssertionError("Unexpected connection")),
            redirect_stdout(output),
        ):
            with pytest.raises(SystemExit) as result:
                main()
            assert not result.value.code
        return output.getvalue().encode()


async def test_cli_selects_only_the_site_extractors(monkeypatch: pytest.MonkeyPatch) -> None:
    class FirstRequest(BaseException):
        pass

    def intercept(ydl: Any, request: Any) -> None:
        registered = {ie.IE_NAME.lower() for ie in ydl._ies.values()}
        assert registered == set(site.extractors.split(","))
        assert not {"generic", "instagram"} & registered
        assert not ydl.params.get("cookiefile")
        destination = urlsplit(str(request.url))
        assert destination.scheme == "https" and site.allows_network_host(
            destination.hostname or ""
        )
        raise FirstRequest

    monkeypatch.setattr("yt_dlp.YoutubeDL.urlopen", intercept)
    runner = OfflineCLI()
    for url in [*PUBLIC.values(), "https://clips.twitch.tv/AbcDEF"]:
        target = parse_url(url)
        site = SITES[target.key]
        if target.key != "threads":
            with pytest.raises(FirstRequest):
                await runner.extract(target.url, public_source=target.key)
    with pytest.raises(ValueError):
        await runner.extract("https://www.instagram.com/reel/Example01/", public_source="facebook")
    with pytest.raises(ValueError):
        await runner.extract(TWEET, public_source="twitter", extractors=("generic",))


async def test_cli_resolves_and_acquires_one_rutube_clip(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = b"synthetic-video-data" * 64
    response = importlib.import_module("yt_dlp.networking").Response

    def intercept(_ydl: Any, request: Any) -> object:
        path = urlsplit(str(request.url)).path
        if path.startswith("/api/video/"):
            data = b'{"title":"Demo","duration":4}'
        elif path.startswith("/api/play/options/"):
            data = b'{"video_balancer":{"short":"https://cdn.rutube.ru/short.mp4"}}'
        else:
            assert path == "/short.mp4"
            data = payload
        return response(io.BytesIO(data), request.url, {"Content-Length": str(len(data))})

    monkeypatch.setattr("yt_dlp.YoutubeDL.urlopen", intercept)
    service = resolver(OfflineCLI())
    result = await PublicVideoAdapter("rutube", service).resolve(context(PUBLIC["rutube"]))
    spec = result.items[0].variants[0].fetch_spec
    assert result.title == "Demo" and spec
    async with PublicVideoFetchBackend(service, FfmpegRunner()).stream(spec) as stream:
        assert b"".join([chunk async for chunk in stream.chunks]) == payload


async def test_share_link_rejects_cross_site_redirect_before_fetch() -> None:
    calls: list[str] = []

    def redirect(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(302, headers={"location": TWEET})

    adapter = PublicVideoAdapter("tiktok", resolver(transport=httpx.MockTransport(redirect)))
    with pytest.raises(UnsafeDestinationError):
        await adapter.resolve(context("https://vm.tiktok.com/Code12/"))
    assert calls == ["https://vm.tiktok.com/Code12/"]


async def test_anonymous_post_preserves_entry_id_and_never_queues_signed_urls() -> None:
    runner = Runner(
        {
            "entries": [
                None,
                {"id": "v_2", "url": "https://video.twimg.com/v.mp4?sig=private", "duration": 1.5},
                {"id": "v_2"},
                {"id": "v_4"},
            ]
        }
    )
    service = resolver(runner)
    result = await PublicVideoAdapter("twitter", service).resolve(context(TWEET))
    assert runner.calls == [(TWEET, "twitter")]
    assert [item.external_id for item in result.items] == ["v_2", "v_4"]
    assert result.items[0].duration_ms == 1500
    assert "private" not in str(result)
    spec = result.items[0].variants[0].fetch_spec
    assert spec and spec.backend_key == "public_video" and spec.auth_profile is None
    backend = PublicVideoFetchBackend(service, FfmpegRunner())
    async with backend.stream(spec) as response:
        assert [chunk async for chunk in response.chunks] == [b"public-video"]
    with pytest.raises(PermanentJobError):
        async with backend.stream(replace(spec, source_key="facebook")):
            pytest.fail("mismatched source was accepted")


@pytest.mark.parametrize(
    "info",
    [
        {"is_live": True},
        {"has_drm": True},
        {"availability": "private"},
        {"entries": [{"id": "one"}] * 21},
    ],
)
async def test_disallow_live_drm_restricted_or_unbounded_content(info: dict[str, object]) -> None:
    with pytest.raises(PermanentJobError):
        await PublicVideoAdapter("twitter", resolver(Runner(info))).resolve(context(TWEET))


async def test_no_auth_on_rate_limit() -> None:
    access = AsyncMock(spec=SourceAccessService)
    access.execute_access.return_value = (None, None)
    service = resolver(Runner(YtDlpExecutionError("failed", 1, "HTTP Error 429")), access=access)
    await PublicVideoAdapter("twitter", service).resolve(context(TWEET))
    call = access.execute_access.await_args
    assert call.args[:2] == ("twitter", SourceAuthPolicy.ANONYMOUS_ONLY)
    assert call.kwargs["persist_source_cooldown"]
    with pytest.raises(SourceAccessFailure) as failure:
        await call.args[2](None)
    assert failure.value.kind == SourceAccessFailureKind.RATE_LIMITED


def thread_html() -> bytes:
    post = {
        "code": "Post_12",
        "caption": {"text": "Demo"},
        "user": {"username": "author"},
        "carousel_media": [
            {
                "pk": "13",
                "image_versions2": {
                    "candidates": [{"url": "https://img.fbcdn.net/photo.jpg?sig=private"}]
                },
            },
            {
                "pk": "44",
                "video_versions": [
                    {"url": "https://img.fbcdn.net/low.mp4", "width": 120, "height": 120},
                    {
                        "url": "https://img.cdninstagram.com/clip.mp4?sig=private",
                        "width": 480,
                        "height": 480,
                    },
                ],
            },
        ],
    }
    return (
        '<script type="application/json">'
        + json.dumps({"data": [post, {"code": "other"}]})
        + "</script>"
    ).encode()


async def test_threads_order_filter_and_single_snapshot_for_gallery() -> None:
    calls: list[str] = []

    def page(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(
            200, content=thread_html() if request.url.host == "www.threads.com" else b"media"
        )

    service = resolver(transport=httpx.MockTransport(page))
    adapter = PublicVideoAdapter("threads", service)
    post = await adapter.resolve(context(THREAD))
    assert (post.author, post.description) == ("author", "Demo")
    assert [item.media_kind for item in post.items] == ["image", "video"]
    assert "private" not in str(post)
    selected = await adapter.resolve(context(THREAD, "video"))
    assert selected.items[0].external_id == post.items[1].external_id
    backend = PublicVideoFetchBackend(service, FfmpegRunner())
    for item in post.items:
        spec = item.variants[0].fetch_spec
        assert spec
        async with backend.stream(spec) as response:
            assert [chunk async for chunk in response.chunks] == [b"media"]
    assert calls == ["/@demo/post/Post_12", "/photo.jpg", "/clip.mp4"]
    with pytest.raises(PermanentJobError):
        parse_post(thread_html(), "unrelated")


async def test_tiktok_restricted_post_reports_access_problem() -> None:
    failure = YtDlpExecutionError(
        "unavailable", 1, "Your IP address is blocked from accessing this post"
    )
    adapter = PublicVideoAdapter("tiktok", resolver(Runner(failure)))
    with pytest.raises(PermanentJobError) as caught:
        await adapter.resolve(context(PUBLIC["tiktok"]))
    assert caught.value.code == "source_access_private_or_restricted"
