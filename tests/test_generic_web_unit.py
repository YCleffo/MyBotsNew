from __future__ import annotations

from uuid import uuid4

import httpx
import pytest

from mybots.sources.generic_web.adapter import GenericWebAdapter
from mybots.sources.models import DownloadContext, ResolvedContent
from mybots.storage.http import SafeHttpClient, UnsafeDestinationError

_PAGE = "https://example.test/post/42"


def _context(action: str = "auto", url: str = _PAGE) -> DownloadContext:
    return DownloadContext(uuid4(), url, url, action)


def _media(content: ResolvedContent) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    for index, item in enumerate(content.items, 1):
        assert index == item.position
        assert len(item.variants) == 1
        spec = item.variants[0].fetch_spec
        assert spec and spec.backend_key == "safe_http" and spec.auth_profile is None
        result.append((item.media_kind, spec.locator))
    return result


@pytest.mark.asyncio
async def test_responsive_images_keep_only_the_best_variant_in_order() -> None:
    content = await GenericWebAdapter().resolve(
        _context(),
        body=b"""
        <picture>
          <source srcset=" , /wide.webp?dims=1600,900 1600w, , /tiny.webp 100w,">
          <img src="/fallback.jpg" srcset="/mid.jpg 720w,">
        </picture>
        <img src="/lazy.png" data-srcset=" , data:image/png;base64,aaaa 10x, /detail 2.5x, /low 1x">
        <img src="/fallback.jpg" data-original="/real.jpg" srcset=" , , , ">
        <img srcset="/ignored.jpg nope,   ,">
        <a href="/full.png?q=15#top"><img src="/thumb.jpg"></a>
        <img src="/full.png?q=15">
        <img src="/full.png?q=16">
    """,
    )
    assert _media(content) == [
        ("image", "https://example.test/wide.webp?dims=1600,900"),
        ("image", "https://example.test/detail"),
        ("image", "https://example.test/real.jpg"),
        ("image", "https://example.test/full.png?q=15"),
        ("image", "https://example.test/full.png?q=16"),
    ]


@pytest.mark.asyncio
async def test_opengraph_html_json_ld_and_file_links_share_page_order() -> None:
    page = b"""
        <meta property="og:image" content="http://media.test/image">
        <meta property="og:image:width" content="800">
        <meta property="og:image:secure_url" content="https://media.test/image">
        <meta property="og:video:url" content="/stream?id=4&amp;lang=en">
        <meta property="og:audio:secure_url" content="/sound">
        <meta name="twitter:player" content="/embed">
        <meta name="twitter:player:stream" content="/stream?id=4&amp;lang=en">
        <script type="Application/LD+JSON; charset=utf-8">
            {"@graph":[{"@type":"ItemList","itemListElement":[{"item":{
              "@type":["Thing","VideoObject"],"contentUrl":"./clip","url":"./duplicate",
              "thumbnailUrl":"/preview.png","embedUrl":"https://example.test/player"}}]},
              {"audio":{"contentUrl":"/audio?x=2"}}, {"image":["/a.jpg","/b.jpg"]}]}
        </script>
        <video poster="/poster.jpg">
          <source src="/playlist.m3u8" label="2160p">
          <source src="/low" label="240p">
          <source src="/medium" label="720p">
          <source src="/high" label="1080p">
        </video>
        <audio src="/listen"></audio>
        <a href="/file.MP4?x=1#fragment"></a>
        <a href="/file.MP3?key=2"></a>
        <a href="/guide.PDF?download=1"></a>
        <a href="/other-page"></a>
    """
    content = await GenericWebAdapter().resolve(_context("all"), body=page)
    assert _media(content) == [
        ("image", "https://media.test/image"),
        ("video", "https://example.test/stream?id=4&lang=en"),
        ("audio", "https://example.test/sound"),
        ("video", "https://example.test/post/clip"),
        ("audio", "https://example.test/audio?x=2"),
        ("image", "https://example.test/a.jpg"),
        ("image", "https://example.test/b.jpg"),
        ("video", "https://example.test/medium"),
        ("audio", "https://example.test/listen"),
        ("video", "https://example.test/file.MP4?x=1"),
        ("audio", "https://example.test/file.MP3?key=2"),
        ("document", "https://example.test/guide.PDF?download=1"),
    ]
    pictures = await GenericWebAdapter().resolve(_context("image"), body=page)
    assert ("image", "https://example.test/poster.jpg") in _media(pictures)
    assert ("image", "https://example.test/preview.png") in _media(pictures)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["video", "video_note"])
async def test_filter_before_limit_and_retain_existing_budgets(action: str) -> None:
    adapter = GenericWebAdapter(max_items=1, max_asset_bytes=250, max_total_bytes=512)
    content = await adapter.resolve(
        _context(action),
        body=b'<img src="/a"><source src="/v" type="video/mp4"><video src="/v2"></video>',
    )
    assert _media(content) == [("video", "https://example.test/v")]
    spec = content.items[0].variants[0].fetch_spec
    assert spec and spec.max_bytes == 250 and content.max_total_bytes == 512
    with pytest.raises(ValueError, match="HTML response exceeds"):
        await GenericWebAdapter(max_html_bytes=10).resolve(_context(), body=b"12345678901")


@pytest.mark.asyncio
async def test_skip_unsupported_urls_and_invalid_structured_data() -> None:
    content = await GenericWebAdapter().resolve(
        _context(),
        body=b"""
        <script type="application/ld+json">{invalid]</script>
        <script type="application/ld+json">{"@type":[{},[]],"url":"ignored"}</script>
        <a href="http://[invalid.jpg">invalid</a>
        <video src="file:///invalid.mp4"></video>
        <img src="data:image/gif;base64,AAA="><img src="javascript:invalid()">
        <img src="https://user:pass@example.test/pic.png"><img src="   ">
        <img src="/ok.png">
    """,
    )
    assert _media(content) == [("image", "https://example.test/ok.png")]


@pytest.mark.asyncio
async def test_links_use_the_html_base_and_do_not_depend_on_system_mime_tables() -> None:
    content = await GenericWebAdapter().resolve(
        _context(),
        body=b"""
        <base href="/gallery/">
        <a href="image.WebP?width=640">image</a>
        <a href="voice.m4a">voice</a>
        <a href="movie.mkv">video</a>
        """,
    )
    assert _media(content) == [
        ("image", "https://example.test/gallery/image.WebP?width=640"),
        ("audio", "https://example.test/gallery/voice.m4a"),
        ("video", "https://example.test/gallery/movie.mkv"),
    ]


@pytest.mark.asyncio
async def test_mime_and_signed_query_on_direct_links() -> None:
    url = "https://example.test/file.mp4?token=example&mode=one"
    adapter = GenericWebAdapter()
    context = _context(url=url)
    assert _media(await adapter.resolve(context, content_type="application/octet-stream")) == [
        ("video", url)
    ]
    assert _media(await adapter.resolve(context, content_type="Audio/MPEG; charset=utf-8")) == [
        ("audio", url)
    ]


@pytest.mark.asyncio
async def test_relative_links_follow_final_page_url_without_fetching_candidates() -> None:
    requests: list[str] = []

    class Resolver:
        def resolve(self, hostname: str, port: int) -> list[str]:
            return ["93.184.216.34"]

    def page(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if len(requests) == 1:
            return httpx.Response(302, headers={"location": "/assets/page"})
        return httpx.Response(
            200, headers={"content-type": "text/html; charset=utf-8"}, text='<img src="one.jpg">'
        )

    client = SafeHttpClient(transport=httpx.MockTransport(page), resolver=Resolver())
    result = await GenericWebAdapter(http_client=client).resolve(_context())
    assert requests == [_PAGE, "https://example.test/assets/page"]
    assert _media(result) == [("image", "https://example.test/assets/one.jpg")]


@pytest.mark.asyncio
async def test_generic_web_does_not_visit_instagram_profiles_or_redirects() -> None:
    class Resolver:
        def resolve(self, hostname: str, port: int) -> list[str]:
            return ["93.184.216.34"]

    calls: list[str] = []

    def redirect(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://instagram.com/profile/"})

    client = SafeHttpClient(transport=httpx.MockTransport(redirect), resolver=Resolver())
    adapter = GenericWebAdapter(http_client=client)
    assert not adapter.match("https://www.instagram.com/profile/")
    assert not adapter.match("https://instagr.am/x")
    assert adapter.match("https://notinstagram.com/x")
    with pytest.raises(UnsafeDestinationError):
        await adapter.resolve(_context())
    assert calls == [_PAGE]
