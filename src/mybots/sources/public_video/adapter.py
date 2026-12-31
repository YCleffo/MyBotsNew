"""One durable post and asset pipeline for supported public video sites."""

from __future__ import annotations

import asyncio
import re
import tempfile
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TypeVar, cast
from urllib.parse import urlsplit

from mybots.core.errors import PermanentJobError, SourceNotSupportedError
from mybots.downloads.quality import VideoQuality
from mybots.media.ffmpeg import FfmpegError, FfmpegRunner
from mybots.sources.access.models import (
    FailureScope,
    SourceAccessFailure,
    SourceAccessFailureKind,
    SourceAuthPolicy,
)
from mybots.sources.access.service import SourceAccessService
from mybots.sources.backends.yt_dlp import (
    YtDlpAssetTooLargeError,
    YtDlpError,
    YtDlpExecutionError,
    YtDlpRunner,
    YtDlpTimeoutError,
    local_media_response,
)
from mybots.sources.fetch import FetchSpec
from mybots.sources.models import (
    DownloadContext,
    MediaVariant,
    NormalizedSource,
    ResolvedContent,
    ResolvedItem,
)
from mybots.sources.public_video.catalog import MAX_ITEMS, SITES, Target, parse_url
from mybots.sources.public_video.threads import ThreadsReader, validate_media
from mybots.storage.http import (
    RemoteHttpStatusError,
    SafeHttpClient,
    StreamResponse,
    UnsafeDestinationError,
)

_T = TypeVar("_T")
_ITEM_ID = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_ACTIONS = {"auto", "all", "video", "audio", "image", "metadata_only"}
_BACKEND = "public_video"


def _rate_limited(delay: float | None = None) -> SourceAccessFailure:
    return SourceAccessFailure(
        SourceAccessFailureKind.RATE_LIMITED,
        "Public source is cooling down",
        scope=FailureScope.SOURCE,
        retryable=True,
        cooldown_seconds=delay or 120.0,
    )


def _classify(exc: YtDlpError) -> Exception:
    message = exc.stderr.lower() if isinstance(exc, YtDlpExecutionError) else ""
    if any(word in message for word in ("http error 429", "rate limit", "too many requests")):
        return _rate_limited()
    if isinstance(exc, YtDlpAssetTooLargeError) or "larger than max-filesize" in message:
        return PermanentJobError("Public media exceeds size limit", "asset_size_limit_exceeded")
    if any(
        word in message
        for word in (
            "private",
            "login",
            "log in",
            "sign in",
            "captcha",
            "challenge",
            "http error 403",
            "ip address is blocked",
            "drm",
        )
    ):
        return PermanentJobError("Public access unavailable", "source_access_private_or_restricted")
    if isinstance(exc, YtDlpTimeoutError) or any(
        word in message
        for word in ("timed out", "http error 5", "temporary failure", "connection reset")
    ):
        return SourceAccessFailure(
            SourceAccessFailureKind.NETWORK,
            "Public source temporarily unavailable",
            scope=FailureScope.TRANSPORT,
            retryable=True,
        )
    return PermanentJobError("Public media unavailable", "source_access_not_found")


def _text(value: object, limit: int = 255) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip()[:limit] or None


class PublicVideoResolver:
    def __init__(
        self,
        runner: YtDlpRunner,
        http: SafeHttpClient,
        *,
        max_asset_bytes: int,
        max_total_bytes: int,
        access_service: SourceAccessService | None = None,
    ) -> None:
        self.runner = runner
        self.http = http
        self.max_asset_bytes = max_asset_bytes
        self.max_total_bytes = max_total_bytes
        self.access = access_service
        self.threads = ThreadsReader(http)

    async def anonymous(self, key: str, operation: Callable[[], Awaitable[_T]]) -> _T:
        async def attempt(_cookies: Path | None) -> _T:
            try:
                return await operation()
            except YtDlpError as exc:
                raise _classify(exc) from None
            except RemoteHttpStatusError as exc:
                if exc.status_code == 429:
                    raise _rate_limited(exc.retry_after_seconds) from None
                raise

        if self.access is None:
            return await attempt(None)
        result, _ = await self.access.execute_access(
            key, SourceAuthPolicy.ANONYMOUS_ONLY, attempt, persist_source_cooldown=True
        )
        return result

    async def expand(self, target: Target) -> Target:
        def allowed(url: str) -> None:
            try:
                if urlsplit(url).scheme == "https" and parse_url(url).key == target.key:
                    return
            except ValueError:
                pass
            raise UnsafeDestinationError("Unexpected public share redirect")

        async with self.http.fetch_stream(
            target.url, max_bytes=4 * 1024 * 1024, validate_destination=allowed
        ) as response:
            result = parse_url(response.url)
        if result.short:
            raise PermanentJobError("Unresolved share link", "source_access_not_found")
        return result

    async def metadata(self, target: Target) -> dict[str, object]:
        if target.key != "threads":
            return await self.runner.extract(
                target.url,
                public_source=target.key,
                allow_missing_formats=target.key == "pinterest",
            )
        post = await self.threads.read(target)
        return {
            "title": post.title,
            "description": post.description,
            "uploader": post.author,
            "entries": [
                {"id": item.id, "image_only": not item.video, "thumbnail": bool(item.image)}
                for item in post.media
            ],
        }


def _check_public(info: dict[str, object]) -> None:
    if info.get("availability") not in (None, "public") or info.get("has_drm"):
        raise PermanentJobError("Restricted media", "source_access_private_or_restricted")
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
        raise PermanentJobError(
            "Only completed video recordings are supported", "active_live_not_supported"
        )


class PublicVideoAdapter:
    def __init__(self, key: str, resolver: PublicVideoResolver) -> None:
        if key not in SITES:
            raise ValueError("Unknown public video source")
        self.key = key
        self.resolver = resolver

    def match(self, url: str) -> bool:
        try:
            return parse_url(url).key == self.key
        except ValueError:
            return False

    async def normalize(self, url: str) -> NormalizedSource:
        if not self.match(url):
            raise SourceNotSupportedError()
        target = parse_url(url)
        return NormalizedSource(
            target.url, target.url, None if target.short else target.external_id, self.key
        )

    async def resolve(self, context: DownloadContext) -> ResolvedContent:
        if context.action not in _ACTIONS or not self.match(context.normalized_url):
            raise PermanentJobError("Invalid public media request", "source_not_supported")
        target = parse_url(context.normalized_url)

        async def load() -> ResolvedContent:
            canonical = await self.resolver.expand(target) if target.short else target
            info = await self.resolver.metadata(canonical)
            return self._content(canonical, info, context.action, context.video_quality)

        return await self.resolver.anonymous(self.key, load)

    def _content(
        self, target: Target, info: dict[str, object], action: str, quality: VideoQuality
    ) -> ResolvedContent:
        _check_public(info)
        raw = info.get("entries")
        rows = cast(list[object], raw) if isinstance(raw, list) else [info]
        if len(rows) > MAX_ITEMS:
            raise PermanentJobError("Public gallery exceeds the item limit", "collection_limit")
        seen: set[str] = set()
        items: list[ResolvedItem] = []
        for index, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                continue
            data = cast(dict[str, object], row)
            _check_public(data)
            identifier = str(data.get("id") or "")
            if not _ITEM_ID.fullmatch(identifier) or identifier in seen:
                continue
            seen.add(identifier)
            image_only = data.get("image_only") or (
                self.key == "pinterest" and not data.get("formats") and not data.get("url")
            )
            if (image_only and action in {"video", "audio"}) or (
                action == "image" and not (data.get("thumbnail") or data.get("thumbnails"))
            ):
                continue
            kind = (
                "image"
                if image_only or action == "image"
                else "audio"
                if action == "audio"
                else "video"
            )
            variants: list[MediaVariant] = []
            if action != "metadata_only":
                role = (
                    "audio"
                    if kind == "audio"
                    else "thumbnail"
                    if kind == "image" and not image_only
                    else "original"
                )
                variants.append(
                    MediaVariant(
                        kind=kind,
                        asset_role=role,
                        fetch_spec=FetchSpec(
                            _BACKEND,
                            target.url,
                            f"{self.key}_{kind}",
                            source_key=self.key,
                            max_bytes=self.resolver.max_asset_bytes,
                            metadata={"item_id": identifier, "index": index, "kind": kind},
                        ).with_video_quality(kind, quality),
                    )
                )
            duration = data.get("duration")
            items.append(
                ResolvedItem(
                    len(items) + 1,
                    identifier,
                    kind,
                    title=_text(data.get("title"), 1000),
                    duration_ms=int(duration * 1000)
                    if isinstance(duration, (int, float)) and 0 < duration < 1e8
                    else None,
                    variants=variants,
                    metadata={"url": target.url},
                )
            )
        if not items:
            raise PermanentJobError("No matching public media", "source_access_not_found")
        return ResolvedContent(
            self.key,
            target.url,
            target.external_id,
            "collection" if len(items) > 1 else "single",
            title=_text(info.get("title"), 1000),
            description=_text(info.get("description"), 4000),
            author=_text(info.get("uploader")) or _text(info.get("channel")),
            items=items,
            max_total_bytes=self.resolver.max_total_bytes,
            metadata={"skipped_item_count": len(rows) - len(items)},
        )


class PublicVideoFetchBackend:
    key = _BACKEND

    def __init__(self, resolver: PublicVideoResolver, ffmpeg: FfmpegRunner) -> None:
        self.resolver = resolver
        self.ffmpeg = ffmpeg

    @asynccontextmanager
    async def stream(self, spec: FetchSpec) -> AsyncGenerator[StreamResponse]:
        invalid = PermanentJobError("Invalid public media intent", "invalid_asset_job")
        try:
            target = parse_url(spec.locator)
        except ValueError:
            raise invalid from None
        identifier, index = spec.metadata.get("item_id"), spec.metadata.get("index")
        kind, limit = spec.metadata.get("kind"), spec.max_bytes
        if (
            spec.backend_key != self.key
            or target.key != spec.source_key
            or target.short
            or target.url != spec.locator
            or spec.auth_profile
            or spec.headers
            or not isinstance(identifier, str)
            or not _ITEM_ID.fullmatch(identifier)
            or type(index) is not int
            or not 1 <= index <= MAX_ITEMS
            or not isinstance(kind, str)
            or kind not in {"image", "video", "audio"}
            or spec.variant_key != spec.video_quality.variant(f"{target.key}_{kind}")
            or limit is None
            or not 0 < limit <= self.resolver.max_asset_bytes
        ):
            raise invalid
        with tempfile.TemporaryDirectory(prefix="mybots-public-video-") as directory:
            folder = Path(directory)

            async def fetch() -> Path:
                if target.key == "threads":
                    return await self._thread_file(
                        target, identifier, kind, folder, limit, spec.video_quality
                    )
                return await self.resolver.runner.download(
                    target.url,
                    mode="thumbnail" if kind == "image" else kind,
                    output_dir=folder,
                    max_bytes=limit,
                    public_source=target.key,
                    public_item=(index, identifier),
                    video_quality=spec.video_quality,
                )

            path = await self.resolver.anonymous(target.key, fetch)
            if path.stat().st_size > limit:
                raise PermanentJobError("Media exceeds limit", "asset_size_limit_exceeded")
            yield local_media_response(target.url, path)

    async def _thread_file(
        self,
        target: Target,
        identifier: str,
        kind: str,
        folder: Path,
        limit: int,
        quality: VideoQuality,
    ) -> Path:
        post = await self.resolver.threads.read(target)
        item = next((row for row in post.media if row.id == identifier), None)
        url = (item.image if kind == "image" else item.select_video(quality)) if item else None
        if not url:
            raise PermanentJobError("Threads media unavailable", "source_access_not_found")
        path = folder / ("image.jpg" if kind == "image" else "video.mp4")
        try:
            async with self.resolver.http.fetch_stream(
                url, max_bytes=limit, validate_destination=validate_media
            ) as response:
                with path.open("wb") as stream:
                    async for chunk in response.chunks:
                        await asyncio.to_thread(stream.write, chunk)
        except RemoteHttpStatusError:
            self.resolver.threads.invalidate(target)
            raise
        if kind != "audio":
            return path
        output = folder / "audio.m4a"
        try:
            await self.ffmpeg.run(
                [
                    "-loglevel",
                    "error",
                    "-protocol_whitelist",
                    "file",
                    "-f",
                    "mov",
                    "-i",
                    str(path),
                    "-map",
                    "0:a:0",
                    "-c:a",
                    "aac",
                    str(output),
                ],
                output=output,
            )
        except FfmpegError:
            raise PermanentJobError("Audio unavailable", "source_audio_unavailable") from None
        return output
