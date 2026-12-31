"""Read public Threads post media. Ignore feeds, replies, and profile avatars."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import cast
from urllib.parse import urlsplit

from mybots.core.errors import PermanentJobError
from mybots.downloads.quality import VideoQuality
from mybots.sources.public_video.catalog import MAX_ITEMS, SITES, Target, parse_url
from mybots.storage.http import SafeHttpClient, UnsafeDestinationError


@dataclass(frozen=True, slots=True)
class ThreadMedia:
    id: str
    video: str | None
    image: str | None
    versions: tuple[tuple[int, int, str], ...] = ()

    def select_video(self, quality: VideoQuality) -> str | None:
        if not self.versions:
            return self.video
        return max(self.versions, key=lambda row: quality.rank(row[0], row[1]))[2]


@dataclass(frozen=True, slots=True)
class Post:
    title: str
    description: str
    author: str
    media: tuple[ThreadMedia, ...]


def validate_media(url: str) -> None:
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if (
            parts.scheme == "https"
            and parts.netloc.lower() == host
            and "\\" not in url
            and not any(ord(char) <= 32 for char in url)
            and SITES["threads"].allows_network_host(host)
        ):
            return
    except ValueError:
        pass
    raise UnsafeDestinationError("Unexpected Threads media destination")


def _media_url(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 8192:
        return None
    try:
        validate_media(value)
    except UnsafeDestinationError:
        return None
    return value


def _record(value: object) -> dict[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _entries(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def _versions(rows: object) -> tuple[tuple[int, int, str], ...]:
    sizes: list[tuple[int, int, str]] = []
    for entry in _entries(rows):
        row = _record(entry)
        if url := _media_url(row.get("url")):
            w, h = row.get("width"), row.get("height")
            sizes.append((w if isinstance(w, int) else 0, h if isinstance(h, int) else 0, url))
    return tuple(sizes)


def _largest(versions: tuple[tuple[int, int, str], ...]) -> str | None:
    return max(versions, key=lambda row: row[0] * row[1])[2] if versions else None


class _PostParser(HTMLParser):
    def __init__(self, code: str) -> None:
        super().__init__()
        self.code = code
        self.post: dict[str, object] = {}
        self.tags: dict[str, str] = {}
        self._json = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        fields = dict(attrs)
        if tag == "script" and fields.get("type") in {"application/json", "application/ld+json"}:
            self._json = True
        if tag == "meta":
            name = fields.get("property") or fields.get("name") or ""
            if name.startswith("og:") and (value := fields.get("content")):
                self.tags.setdefault(name, value)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._json = False

    def handle_data(self, data: str) -> None:
        if not self._json or self.post:
            return
        try:
            stack: list[object] = [json.loads(data)]
        except (ValueError, RecursionError):
            return
        while stack:
            value = stack.pop()
            row = _record(value)
            if row.get("code") == self.code and any(
                row.get(key) for key in ("carousel_media", "video_versions", "image_versions2")
            ):
                self.post = row
                return
            stack.extend(row.values() if row else _entries(value))


def parse_post(body: bytes, code: str) -> Post:
    parser = _PostParser(code)
    parser.feed(body.decode("utf-8", errors="replace"))
    parser.close()
    post, tags = parser.post, parser.tags
    if post.get("is_private") or _record(post.get("user")).get("is_private"):
        raise PermanentJobError("Private Threads post", "source_access_private_or_restricted")
    rows = _entries(post.get("carousel_media")) or [post]
    if len(rows) > MAX_ITEMS:
        raise PermanentJobError("Too many Threads items", "collection_limit")
    media: list[ThreadMedia] = []
    for item in rows:
        row = _record(item)
        versions = _versions(row.get("video_versions"))
        video = _largest(versions)
        image = _largest(_versions(_record(row.get("image_versions2")).get("candidates")))
        if not post:
            video = _media_url(tags.get("og:video:secure_url") or tags.get("og:video"))
            image = _media_url(tags.get("og:image"))
        if not (video or image):
            raise PermanentJobError("No public Threads media", "source_access_not_found")
        # Stable item identity, independent of signed query values and carousel order.
        raw_id = str(row.get("pk") or row.get("id") or urlsplit(video or image or "").path)
        identifier = hashlib.sha256(raw_id.encode()).hexdigest()[:24]
        media.append(ThreadMedia(identifier, video, image, versions))
    return Post(
        tags.get("og:title", "")[:1000],
        str(_record(post.get("caption")).get("text") or tags.get("og:description", ""))[:4000],
        str(_record(post.get("user")).get("username") or "")[:255],
        tuple(media),
    )


class ThreadsReader:
    """Share a short-lived in-memory snapshot between a post's acquisition jobs."""

    def __init__(self, http: SafeHttpClient) -> None:
        self.http = http
        self._lock = asyncio.Lock()
        self._cache: dict[str, tuple[float, Post]] = {}

    def invalidate(self, target: Target) -> None:
        self._cache.pop(target.external_id, None)

    async def read(self, target: Target) -> Post:
        def validate_post(url: str) -> None:
            try:
                candidate = parse_url(url)
                if (
                    urlsplit(url).scheme == "https"
                    and candidate.key == "threads"
                    and candidate.external_id == target.external_id
                ):
                    return
            except ValueError:
                pass
            raise UnsafeDestinationError("Unexpected Threads post redirect")

        async with self._lock:
            cached = self._cache.get(target.external_id)
            if cached and cached[0] > time.monotonic():
                return cached[1]
            async with self.http.fetch_stream(
                target.url, max_bytes=4 * 1024 * 1024, validate_destination=validate_post
            ) as response:
                body = b"".join([chunk async for chunk in response.chunks])
            post = await asyncio.to_thread(parse_post, body, target.external_id)
            if len(self._cache) >= 32:
                self._cache.pop(next(iter(self._cache)))
            self._cache[target.external_id] = time.monotonic() + 90, post
            return post
