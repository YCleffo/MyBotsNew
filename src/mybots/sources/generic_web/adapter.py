from __future__ import annotations

import hashlib
import json
import mimetypes
import re
from collections.abc import Iterator
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urljoin, urlsplit

if TYPE_CHECKING:
    from mybots.sources.backends.yt_dlp import YtDlpRunner

from mybots.downloads.models import DownloadAction
from mybots.downloads.quality import VideoQuality
from mybots.sources.fetch import FetchSpec
from mybots.sources.instagram.urls import reserved_host, validate_unscoped_destination
from mybots.sources.models import (
    DownloadContext,
    MediaVariant,
    NormalizedSource,
    ResolvedContent,
    ResolvedItem,
)
from mybots.storage.http import SafeHttpClient

_MEDIA = {"image", "video", "audio", "document"}
_HTML = {"text/html", "application/xhtml+xml"}
_GROUPS = {"picture": "image", "video": "video", "audio": "audio"}
_SCHEMA_TYPES = {"ImageObject": "image", "VideoObject": "video", "AudioObject": "audio"}
# The system MIME database is different on Windows and in minimal Linux images.
_EXTRA_EXTENSIONS = {
    "audio": (".flac", ".m4a", ".ogg", ".oga", ".wav"),
    "video": (".avi", ".m4v", ".mkv", ".ogv"),
    "image": (".jxl", ".webp"),
}
_META = {
    "og:image": "image",
    "og:audio": "audio",
    "og:video": "video",
    "twitter:image": "image",
    "twitter:image:src": "image",
    "twitter:player:stream": "video",
}
_SRCSET_URL = re.compile(r"[^\s,]\S*")
_DESCRIPTOR = re.compile(r"(\d{1,7}(?:\.\d{1,4})?)(w|x)")
_RESOLUTION = re.compile(r"(\d{1,7})p?")


def _mime(value: str | None) -> str:
    return (value or "").partition(";")[0].strip().lower()


def _kind(url: str, mime: str | None = None) -> str | None:
    value = _mime(mime)
    if value in {"", "application/octet-stream", "application/ogg"}:
        path = urlsplit(url).path.lower()
        for kind, extensions in _EXTRA_EXTENSIONS.items():
            if path.endswith(extensions):
                return kind
        value = mimetypes.guess_type(path, strict=False)[0] or ""
    major = value.partition("/")[0]
    if major in {"image", "video", "audio"}:
        return major
    return "document" if value == "application/pdf" else None


def _url(base: str, value: object) -> str | None:
    if not isinstance(value, str) or not (value := value.strip()) or value.startswith("#"):
        return None
    try:
        parts = urlsplit(urljoin(base, value))
        if (
            parts.scheme in {"http", "https"}
            and parts.hostname
            and not reserved_host(parts.hostname)
            and parts.username is None
            and parts.password is None
            and parts.port != 0
        ):
            return parts._replace(fragment="").geturl()
    except ValueError:
        pass
    return None


def _srcset(text: str, width: int) -> Iterator[tuple[str, float]]:
    # A URL can contain commas (including signed queries or data URLs).
    cursor = 0
    while match := _SRCSET_URL.search(text, cursor):
        raw, cursor = match.group(), match.end()
        if raw.endswith(","):
            yield raw.rstrip(","), width
            continue
        end = text.find(",", cursor)
        descriptor = text[cursor : end if end != -1 else None].strip()
        cursor = end + 1 if end != -1 else len(text)
        if not descriptor:
            yield raw, width
        elif size := _DESCRIPTOR.fullmatch(descriptor):
            score = float(size[1]) * (width if size[2] == "x" else 1)
            if score > 0:
                yield raw, score


@dataclass(frozen=True, slots=True)
class _Candidate:
    url: str
    kind: str
    quality: float = 0


class _Parser(HTMLParser):
    def __init__(self, base: str, action: str, limit: int, quality: VideoQuality) -> None:
        super().__init__()
        self.base = base
        self._page_url = base
        self.action = "video" if action == DownloadAction.VIDEO_NOTE else action
        self.limit = limit
        self.quality = quality
        self.candidates: dict[str, str] = {}
        self._script: list[str] | None = None
        self._group: str | None = None
        self._best: _Candidate | None = None
        self._linked_image = False

    def _add(self, candidate: _Candidate | None) -> None:
        if candidate is None or len(self.candidates) >= self.limit:
            return
        if self.action not in _MEDIA or candidate.kind == self.action:
            self.candidates.setdefault(candidate.url, candidate.kind)

    def _candidate(
        self, raw: object, kind: str | None = None, quality: float = 0
    ) -> _Candidate | None:
        url = _url(self.base, raw)
        if (
            not url
            or url == self._page_url
            or urlsplit(url).path.lower().endswith((".m3u8", ".mpd", ".m3u", ".html", ".htm"))
        ):
            return None
        kind = kind or _kind(url)
        return _Candidate(url, kind, quality) if kind else None

    def _better(self, candidate: _Candidate, previous: _Candidate | None) -> bool:
        if previous is None:
            return True
        if candidate.kind == previous.kind == "video":
            return self.quality.rank(0, candidate.quality) > self.quality.rank(0, previous.quality)
        return candidate.quality > previous.quality

    def _end_group(self) -> None:
        self._add(self._best)
        self._group = self._best = None

    def _element(self, tag: str, attrs: dict[str, str | None]) -> None:
        kind = "image" if tag == "img" else _GROUPS.get(self._group or "")
        mime = _mime(attrs.get("type"))
        if not kind and mime:
            kind = _kind("", mime)
        if self._linked_image and kind == "image":
            return
        size = (
            attrs.get("data-quality")
            or attrs.get("label")
            or attrs.get("height")
            or attrs.get("width")
            or ""
        )
        resolution = _RESOLUTION.fullmatch(size)
        width = int(resolution[1]) if resolution else (0 if kind == "video" else 1)
        if kind == "video" and not (attrs.get("label") or attrs.get("data-quality")):
            dimensions = [
                int(v)
                for name in ("width", "height")
                if (v := attrs.get(name)) and re.fullmatch(r"[0-9]{1,7}", v)
            ]
            width = min(dimensions, default=width)
        best = None
        for key in ("data-original", "data-src", "data-lazy-src", "src"):
            best = self._candidate(attrs.get(key), kind, width if kind in {"audio", "video"} else 0)
            if best:
                break
        for key in ("data-srcset", "srcset"):
            for raw, score in _srcset(attrs.get(key) or "", width):
                option = self._candidate(raw, kind or "image", score)
                if option and self._better(option, best):
                    best = option
        if self._group:
            if best and self._better(best, self._best):
                self._best = best
        else:
            self._add(best)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if len(self.candidates) >= self.limit:
            return
        values = dict(attrs)
        prop = (values.get("property") or values.get("name") or "").strip().lower()
        if self._group and self._group.startswith("og:"):
            if tag == "meta" and prop.startswith(f"{self._group}:"):
                if prop == f"{self._group}:secure_url":
                    secure = self._candidate(values.get("content"), _META[self._group])
                    if secure and secure.url.startswith("https://"):
                        self._best = secure
                return
            self._end_group()
        if tag == "base" and self.base == self._page_url:
            self.base = _url(self.base, values.get("href")) or self.base
        elif tag == "script" and _mime(values.get("type")) == "application/ld+json":
            self._script = []
        elif tag == "meta":
            if prop.startswith("og:"):
                prop = prop.removesuffix(":secure_url").removesuffix(":url")
                if prop in _META:
                    self._group = prop
                    self._best = self._candidate(values.get("content"), _META[prop])
            elif prop in _META or prop == "twitter:player":
                self._add(self._candidate(values.get("content"), _META.get(prop)))
        elif tag == "a":
            candidate = self._candidate(values.get("href"))
            self._linked_image = bool(candidate and candidate.kind == "image")
            self._add(candidate)
        elif tag in _GROUPS:
            self._end_group()
            self._group = tag
            self._element(tag, values)
            if tag == "video" and self.action == "image":
                self._add(self._candidate(values.get("poster"), "image"))
        elif tag in {"source", "img"}:
            self._element(tag, values)

    def handle_data(self, data: str) -> None:
        if self._script is not None:
            self._script.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._linked_image = False
        elif tag == self._group or (
            tag == "head" and self._group and self._group.startswith("og:")
        ):
            self._end_group()
        elif tag == "script" and self._script is not None:
            data, self._script = "".join(self._script), None
            try:
                document: object = json.loads(data)
            except (ValueError, RecursionError):
                return
            self._visit(document)

    def close(self) -> None:
        super().close()
        self._end_group()

    def _visit(self, value: object, hint: str | None = None, depth: int = 0) -> None:
        if depth > 32 or len(self.candidates) >= self.limit:
            return
        if isinstance(value, list):
            for child in cast(list[object], value):
                self._visit(child, hint, depth + 1)
        elif isinstance(value, str) and hint:
            self._add(self._candidate(value, hint))
        elif isinstance(value, dict):
            node = cast(dict[str, object], value)
            names = node.get("@type")
            types = cast(list[object], names) if isinstance(names, list) else [names]
            for name in types:
                if isinstance(name, str) and (kind := _SCHEMA_TYPES.get(name.rsplit("/", 1)[-1])):
                    hint = kind
                    break
            if hint:
                for field in ("contentUrl", "url"):
                    if candidate := self._candidate(node.get(field), hint):
                        self._add(candidate)
                        break
                if self.action == "image" and hint != "image":
                    self._visit(node.get("thumbnailUrl"), "image", depth + 1)
            for key, child in node.items():
                self._visit(child, key if key in {"video", "image", "audio"} else None, depth + 1)


@dataclass
class GenericWebAdapter:
    key: str = "generic_web"
    max_items: int = 50
    http_client: SafeHttpClient | None = None
    max_html_bytes: int = 2 * 1024 * 1024
    max_asset_bytes: int = 100 * 1024 * 1024
    max_total_bytes: int | None = None
    yt_dlp_runner: YtDlpRunner | None = None

    def _variant(self, url: str, kind: str, quality: VideoQuality) -> MediaVariant:
        return MediaVariant(
            kind=kind,
            fetch_spec=FetchSpec(
                backend_key="safe_http",
                locator=url,
                variant_key=f"source-{kind}",
                max_bytes=self.max_asset_bytes,
            ).with_video_quality(kind, quality),
        )

    def match(self, url: str) -> bool:
        return _url("", url) is not None

    async def normalize(self, url: str) -> NormalizedSource:
        canonical = _url("", url)
        if not canonical:
            raise ValueError("unsupported URL")
        return NormalizedSource(canonical, canonical_url=canonical, adapter_key=self.key)

    async def resolve(
        self,
        context: DownloadContext,
        *,
        content_type: str | None = None,
        body: bytes | None = None,
    ) -> ResolvedContent:
        base = context.normalized_url
        if content_type is None and body is None:
            if self.http_client is None:
                raise RuntimeError("GenericWebAdapter requires SafeHttpClient")
            try:
                async with self.http_client.fetch_stream(
                    context.normalized_url,
                    max_bytes=self.max_asset_bytes,
                    validate_destination=validate_unscoped_destination,
                ) as response:
                    base = response.url
                    content_type = _mime(response.content_type)
                    if content_type in _HTML:
                        if (
                            response.content_length is not None
                            and response.content_length > self.max_html_bytes
                        ):
                            raise ValueError("HTML response exceeds configured limit")
                        chunks: list[bytes] = []
                        total = 0
                        async for chunk in response.chunks:
                            total += len(chunk)
                            if total > self.max_html_bytes:
                                raise ValueError("HTML response exceeds configured limit")
                            chunks.append(chunk)
                        body = b"".join(chunks)
            except Exception:
                fallback = await self._resolve_with_ytdlp(context)
                if fallback is not None:
                    return fallback
                raise
        if (content_type or body is None) and (kind := _kind(base, content_type)):
            return ResolvedContent(
                self.key,
                context.normalized_url,
                None,
                "single",
                items=[
                    ResolvedItem(
                        1,
                        None,
                        kind,
                        variants=[
                            self._variant(context.normalized_url, kind, context.video_quality)
                        ],
                    )
                ],
                max_total_bytes=self.max_total_bytes,
            )
        if body is None:
            raise ValueError("HTML body is required for page resolution")
        if len(body) > self.max_html_bytes:
            raise ValueError("HTML response exceeds configured limit")
        parser = _Parser(base, context.action, self.max_items, context.video_quality)
        parser.feed(body.decode("utf-8", errors="replace"))
        parser.close()
        items = [
            ResolvedItem(
                i,
                None,
                kind,
                variants=[self._variant(url, kind, context.video_quality)],
                metadata={"url": url},
            )
            for i, (url, kind) in enumerate(parser.candidates.items(), 1)
        ]
        if not items:
            fallback = await self._resolve_with_ytdlp(context)
            if fallback is not None:
                return fallback
            raise ValueError("no supported media found")
        return ResolvedContent(
            self.key,
            context.normalized_url,
            None,
            "collection" if len(items) > 1 else "single",
            items=items,
            max_total_bytes=self.max_total_bytes,
        )

    async def _resolve_with_ytdlp(self, context: DownloadContext) -> ResolvedContent | None:
        runner = self.yt_dlp_runner
        if runner is None:
            return None
        try:
            info = await runner.extract(context.normalized_url, playlist_end=self.max_items)
        except Exception:
            return None
        raw_entries = info.get("entries")
        rows: list[dict[str, Any]] = []
        if isinstance(raw_entries, list):
            for entry in cast(list[object], raw_entries):
                if isinstance(entry, dict):
                    rows.append(cast(dict[str, Any], entry))
        else:
            rows.append(info)
        items: list[ResolvedItem] = []
        for row in rows[: self.max_items]:
            url_value = ""
            for key in ("webpage_url", "original_url", "url"):
                candidate = row.get(key)
                if isinstance(candidate, str) and candidate.startswith(("http://", "https://")):
                    url_value = candidate
                    break
            if not url_value:
                continue
            formats = row.get("formats")
            has_video = True
            if isinstance(formats, list):
                has_video = any(
                    isinstance(entry, dict)
                    and cast(dict[str, Any], entry).get("vcodec") not in (None, "none")
                    for entry in cast(list[object], formats)
                )
            elif row.get("vcodec") in (None, "none") and not row.get("width"):
                has_video = False
            action = "video" if context.action == "video_note" else context.action
            kind = "audio" if action == "audio" or not has_video else "video"
            if action == "image":
                kind = "video"
            identifier = str(row.get("id") or hashlib.sha256(url_value.encode()).hexdigest()[:16])
            suffix = ".mp3" if kind == "audio" else ".mp4"
            spec = FetchSpec(
                "yt_dlp",
                url_value,
                f"generic_{kind}_{identifier}{suffix}"[:120],
                metadata={"acquisition_mode": kind},
                max_bytes=self.max_asset_bytes,
            ).with_video_quality(kind, context.video_quality)
            duration = row.get("duration")
            duration_ms = int(duration * 1000) if isinstance(duration, (int, float)) else None
            title = row.get("title")
            thumbnail = row.get("thumbnail")
            items.append(
                ResolvedItem(
                    len(items) + 1,
                    f"ytdlp:{identifier}",
                    kind,
                    title=title if isinstance(title, str) else None,
                    duration_ms=duration_ms,
                    thumbnail=thumbnail if isinstance(thumbnail, str) else None,
                    variants=[MediaVariant(kind=kind, fetch_spec=spec)],
                    metadata={"url": url_value, "content_kind": "generic_ytdlp"},
                )
            )
        if not items:
            return None
        return ResolvedContent(
            self.key,
            context.normalized_url,
            None,
            "collection" if len(items) > 1 else "single",
            title=info.get("title") if isinstance(info.get("title"), str) else None,
            items=items,
            max_total_bytes=self.max_total_bytes,
        )
