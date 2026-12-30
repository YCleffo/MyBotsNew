"""Offline public YouTube page fixtures. No yt-dlp, cookies or external requests."""

import json
from unittest.mock import AsyncMock
from urllib.parse import urlencode
from uuid import uuid4

import httpx
import pytest

from mybots.config import YoutubeSettings
from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.sources.access.service import SourceAccessService
from mybots.sources.backends.yt_dlp import YtDlpRunner
from mybots.sources.models import DownloadContext, ResolvedContent
from mybots.sources.youtube.adapter import YouTubeAdapter
from mybots.storage.http import SafeHttpClient

POST_ID = "Ugkx_Test-ABC123"
POST = f"https://www.youtube.com/post/{POST_ID}"
CDN = "https://yt3.ggpht.com"


class FixtureResolver:
    def resolve(self, hostname: str, port: int) -> list[str]:
        assert hostname == "www.youtube.com"
        return ["8.8.8.8"]


def context(action: str = "auto") -> DownloadContext:
    return DownloadContext(uuid4(), POST, POST, action, preferred_auth_profile_id="must-not-use")


def adapter(
    response: httpx.Response, *, limit: int = 10, expected_url: str = POST
) -> YouTubeAdapter:
    called = False

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal called
        assert not called
        called = True
        assert str(request.url) == expected_url
        assert "cookie" not in request.headers and "authorization" not in request.headers
        return response

    runner = AsyncMock(spec=YtDlpRunner)
    runner.extract.side_effect = AssertionError("Only public HTML is allowed")
    access = AsyncMock(spec=SourceAccessService)
    access.execute_access.side_effect = AssertionError("No cookie access allowed")
    return YouTubeAdapter(
        runner,
        YoutubeSettings(max_playlist_items=limit, max_asset_bytes=100_000),
        access,
        http_client=SafeHttpClient(
            resolver=FixtureResolver(), transport=httpx.MockTransport(respond)
        ),
    )


def image(name: str) -> dict[str, object]:
    return {
        "backstageImageRenderer": {
            "image": {
                "thumbnails": [
                    {"url": f"{CDN}/{name}", "width": 1024, "height": 1024},
                    {"url": f"{CDN}/{name}-small", "width": 128, "height": 128},
                    {
                        "url": "https://yt3.ggpht.com.bad.example/image",
                        "width": 4096,
                        "height": 4096,
                    },
                ]
            }
        }
    }


def page(
    attachment: object = None, *, identifier: str = POST_ID, text: str = "Привет"
) -> httpx.Response:
    post = {
        "postId": identifier,
        "contentText": {"runs": [{"text": text}, {"text": "\n<&> }"}]},
        "authorText": {"simpleText": "Канал"},
        "authorThumbnail": {"thumbnails": [{"url": f"{CDN}/avatar"}]},
        "backstageAttachment": attachment,
    }
    data = {
        "contents": [
            {"backstagePostThreadRenderer": {"post": {"backstagePostRenderer": post}}},
            {"backstagePostRenderer": {"postId": "other", "backstageAttachment": image("ad")}},
        ]
    }
    return httpx.Response(
        200, text=f'<script>window["ytInitialData"] = {json.dumps(data)};</script>'
    )


@pytest.mark.parametrize(
    "url",
    [
        f"{POST}?si=tracking#foo",
        f"https://m.youtube.com/channel/UC123/community?lb={POST_ID}&foo=1",
        f"https://youtube.com/@author/community?lb={POST_ID}",
        f"https://youtube.com/@author/posts?lb={POST_ID}",
        f"https://youtube.com/channel/UC123/posts?lb={POST_ID}",
        f"https://youtube.com/community?lb={POST_ID}",
    ],
)
async def test_post_canonical_link(url: str) -> None:
    source = adapter(page())
    assert source.match(url)
    normalized = await source.normalize(url)
    assert normalized.canonical_url == POST and normalized.external_id == POST_ID


@pytest.mark.parametrize(
    "url",
    [
        "https://youtube.com/post/",
        "https://youtube.com/post/a%2Fb",
        "https://youtube.com/channel/UC123/community?lb=one&lb=two",
        "https://youtube.com/channel/UC123/community",
        "https://youtube.com/@author/posts",
        "https://youtu.be/post/Ugx123",
        "https://www.youtube.com.evil.example/post/Ugx123",
    ],
)
def test_post_rejects_ambiguous_urls(url: str) -> None:
    assert not adapter(page()).match(url)


async def test_text_post_has_no_asset_and_is_versioned_after_edit() -> None:
    result = await adapter(page()).resolve(context())
    assert result.description == "Привет\n<&> }" and result.author == "Канал"
    assert result.content_type == "single" and result.auth_profile is None
    [item] = result.items
    assert item.media_kind == "unknown" and not item.variants
    assert item.metadata == {"content_kind": "post", "text_only": True, "url": POST}
    edited = await adapter(page(text="Новый текст")).resolve(context())
    assert edited.items[0].external_id != item.external_id
    with pytest.raises(PermanentJobError) as absent:
        await adapter(page()).resolve(context("image"))
    assert absent.value.code == "no_matching_media"


async def test_shared_video_stays_a_post_with_a_separate_watch_link() -> None:
    attachment = {"videoRenderer": {"videoId": "sdqmf-ZuWJ4", "url": "https://outside.example/"}}
    result = await adapter(page(attachment)).resolve(context())
    assert result.description == "Привет\n<&> }\n\nhttps://www.youtube.com/watch?v=sdqmf-ZuWJ4"
    assert result.items[0].metadata["url"] == POST
    assert not result.items[0].variants
    with pytest.raises(PermanentJobError) as absent:
        await adapter(page(attachment)).resolve(context("image"))
    assert absent.value.code == "no_matching_media"


async def test_poll_includes_choices_in_order_without_signin_endpoints() -> None:
    attachment = {
        "pollRenderer": {
            "choices": [
                {
                    "text": {"runs": [{"text": "Да"}]},
                    "signinEndpoint": {"url": "https://outside.example/"},
                },
                {"text": {"simpleText": "Нет"}},
            ]
        }
    }
    result = await adapter(page(attachment)).resolve(context())
    assert result.description == "Привет\n<&> }\n\n• Да\n• Нет"
    assert result.items[0].metadata["text_only"] is True


@pytest.mark.parametrize("names", [["photo"], ["third", "first", "second"]])
async def test_only_requested_post_images_in_original_order(names: list[str]) -> None:
    attachment = (
        image(names[0])
        if len(names) == 1
        else {"postMultiImageRenderer": {"images": [image(name) for name in names]}}
    )
    result = await adapter(page(attachment)).resolve(context("image"))
    assert result.content_type == ("single" if len(names) == 1 else "collection")
    assert result.description == "Привет\n<&> }"
    assert len(result.items) == len(names)
    for position, (item, name) in enumerate(zip(result.items, names, strict=True), 1):
        assert item.position == position and item.media_kind == "image"
        [variant] = item.variants
        spec = variant.fetch_spec
        assert spec is not None and spec.backend_key == "safe_http"
        assert spec.locator == f"{CDN}/{name}" and spec.max_bytes == 100_000
        assert variant.asset_role == "original" and spec.auth_profile is None
    metadata = await adapter(page(attachment)).resolve(context("metadata_only"))
    assert all(not item.variants for item in metadata.items)


@pytest.mark.parametrize(
    "response",
    [
        page(identifier="another"),
        page({"videoRenderer": {"videoId": "../bad-path"}}),
        page({"backstageImageRenderer": {"image": {"thumbnails": [{"url": "http://localhost/"}]}}}),
        httpx.Response(200, text="var ytInitialData = {bad json};"),
        httpx.Response(200, text="<html>missing</html>"),
        httpx.Response(302, headers={"location": "https://outside.example/"}),
        httpx.Response(404),
    ],
)
async def test_unavailable_post_stays_unavailable(response: httpx.Response) -> None:
    with pytest.raises(PermanentJobError) as error:
        await adapter(response).resolve(context())
    assert error.value.code == "source_access_not_found"


async def test_post_limits_and_permissions() -> None:
    with pytest.raises(PermanentJobError) as limit:
        await adapter(
            page({"postMultiImageRenderer": {"images": [image("a"), image("b")]}}), limit=1
        ).resolve(context())
    assert limit.value.code == "youtube_playlist_limit"
    with pytest.raises(PermanentJobError) as denied:
        await adapter(httpx.Response(403)).resolve(context())
    assert denied.value.code == "source_access_auth_required"
    with pytest.raises(RetryableJobError) as wait:
        await adapter(httpx.Response(429, headers={"Retry-After": "320"})).resolve(context())
    assert wait.value.retry_after_seconds == 320


SEARCH = "https://www.youtube.com/results?search_query=paper+planes"


def search_page(*rows: object) -> httpx.Response:
    sections = [{"itemSectionRenderer": {"contents": rows}}]
    columns = {
        "primaryContents": {"sectionListRenderer": {"contents": sections}},
        "secondaryContents": {
            "videoRenderer": {"videoId": "12345678901", "title": {"simpleText": "Sidebar"}}
        },
    }
    data = {"contents": {"twoColumnSearchResultsRenderer": columns}}
    return httpx.Response(200, text=f"<script>var ytInitialData = {json.dumps(data)};</script>")


async def search(response: httpx.Response) -> ResolvedContent:
    return await adapter(response, expected_url=SEARCH).resolve(
        DownloadContext(uuid4(), SEARCH, SEARCH, "auto", preferred_auth_profile_id="must-not-use")
    )


async def test_search_normalization_and_limits() -> None:
    source = adapter(search_page(), expected_url=SEARCH)
    alias = "https://m.youtube.com/results?sp=ignored&search_query=paper%20planes#other"
    assert source.match(alias)
    assert (await source.normalize(alias)).canonical_url == SEARCH
    cyrillic = "https://www.youtube.com/results?" + urlencode({"search_query": "чай & кофе"})
    assert (await source.normalize(cyrillic)).canonical_url == cyrillic
    assert source.match(SEARCH.split("=")[0] + "=" + "я" * 150)
    for invalid in (
        "https://youtu.be/results?search_query=bad",
        "https://youtube.com/results?search_query=%20",
        "https://youtube.com/results?search_query=bad%00query",
        "https://youtube.com/results?search_query=" + "я" * 151,
        SEARCH + "&search_query=bad",
    ):
        assert not source.match(invalid)


async def test_search_only_five_distinct_ordinary_videos_in_order() -> None:
    def video(number: int, title: str, **extra: object) -> dict[str, object]:
        return {
            "videoRenderer": {
                "videoId": f"V{number:010d}",
                "title": {"runs": [{"text": title}]},
                **extra,
            }
        }

    result = await search(
        search_page(
            {"adSlotRenderer": video(8, "Ad")},
            video(
                9,
                "Live",
                badges=[{"metadataBadgeRenderer": {"style": "BADGE_STYLE_TYPE_LIVE_NOW"}}],
            ),
            video(
                10,
                "Live",
                thumbnailOverlays=[{"thumbnailOverlayTimeStatusRenderer": {"style": "LIVE"}}],
            ),
            video(11, "Ad", isSponsored=True),
            video(12, "Upcoming", upcomingEventData={}),
            video(13, "Unavailable", isPlayable=False),
            video(1, "Один\nи два"),
            video(1, "Duplicate"),
            video(2, "один и два"),
            *(video(i, f"Ролик {i}") for i in range(3, 8)),
        )
    )
    assert result.description
    expected = ["Один и два", "Ролик 3", "Ролик 4", "Ролик 5", "Ролик 6"]
    assert result.description.split("\n\n")[:-1] == [
        f"{pos}. {title}\nhttps://youtu.be/V{number:010d}"
        for pos, (title, number) in enumerate(zip(expected, [1, 3, 4, 5, 6], strict=True), 1)
    ]
    assert "Пришлите ссылку" in result.description
    [item] = result.items
    assert item.metadata["text_only"] is True and item.metadata["content_kind"] == "search"
    assert not item.variants and result.auth_profile is None
    empty = await search(search_page())
    assert "уточнить запрос" in (empty.description or "")
    assert empty.items[0].external_id != item.external_id


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.Response(401), "source_access_auth_required"),
        (
            httpx.Response(302, headers={"location": "https://accounts.google.com/login"}),
            "source_access_auth_required",
        ),
        (
            httpx.Response(
                302, headers={"location": "https://www.youtube.com/watch?v=12345678901"}
            ),
            "source_access_not_found",
        ),
        (search_page({"signInPromoRenderer": {}}), "source_access_auth_required"),
        (httpx.Response(200, text="var ytInitialData = {};"), "source_access_not_found"),
    ],
)
async def test_search_rejects_redirects_and_signin_without_fallback(
    response: httpx.Response, code: str
) -> None:
    with pytest.raises(PermanentJobError) as blocked:
        await search(response)
    assert blocked.value.code == code
