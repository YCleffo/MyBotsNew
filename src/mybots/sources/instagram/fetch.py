"""Acquire one Instagram asset using fresh, short-lived media URLs."""

import asyncio
import tempfile
import time
from collections import OrderedDict
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.downloads.quality import VideoQuality
from mybots.media.ffmpeg import FfmpegError, FfmpegRunner
from mybots.sources.access.models import AuthProfileRef
from mybots.sources.fetch import FetchSpec
from mybots.sources.instagram.adapter import entries
from mybots.sources.instagram.extractor import (
    SOURCE_KEY,
    InstagramExtractor,
    MediaChoice,
    choose_media,
)
from mybots.sources.instagram.urls import InstagramUrl, parse_url, validate_media_destination
from mybots.storage.http import RemoteHttpStatusError, SafeHttpClient, StreamResponse

_CAROUSEL_TTL = 15.0
_CAROUSEL_LIMIT = 8


class InstagramFetchBackend:
    key = SOURCE_KEY

    def __init__(
        self, extractor: InstagramExtractor, http: SafeHttpClient, ffmpeg: FfmpegRunner
    ) -> None:
        self.extractor = extractor
        self.http = http
        self.ffmpeg = ffmpeg
        self._public_carousels: OrderedDict[
            str, tuple[float, dict[tuple[str, str, VideoQuality], MediaChoice]]
        ] = OrderedDict()
        self._refresh_lock = asyncio.Lock()

    async def _choice(
        self,
        target: InstagramUrl,
        profile: AuthProfileRef | None,
        item_id: str,
        kind: str,
        is_collection: bool,
        quality: VideoQuality,
    ) -> MediaChoice | None:
        if (
            kind == "video"
            and not is_collection
            and profile is None
            and item_id == target.external_id
        ):
            if choice := self.extractor.take_clip(target.url, quality):
                return choice
        if not is_collection or profile is not None:
            info, _ = await self.extractor.extract(
                target, profile, allow_cookies=profile is not None
            )
            if isinstance(info.get("entries"), list) != is_collection:
                raise PermanentJobError("Instagram media layout changed", "source_access_not_found")
            for identifier, row in entries(info, target):
                if identifier == item_id:
                    return choose_media(
                        row, "carousel" if is_collection else target.kind, kind, quality
                    )
            return None

        # Sibling jobs share only freshly resolved public URLs, never an operator session.
        async with self._refresh_lock:
            now = time.monotonic()
            while self._public_carousels and next(iter(self._public_carousels.values()))[0] <= now:
                self._public_carousels.popitem(last=False)
            cached = self._public_carousels.get(target.url)
            if cached is not None:
                return cached[1].get((item_id, kind, quality))
            info, _ = await self.extractor.extract(target)
            if not isinstance(info.get("entries"), list):
                raise PermanentJobError("Instagram media layout changed", "source_access_not_found")
            choices = {
                (identifier, action, preset): choice
                for identifier, row in entries(info, target)
                for action in ("image", "video", "audio")
                for preset in (tuple(VideoQuality) if action == "video" else (VideoQuality.MAX,))
                if (choice := choose_media(row, "carousel", action, preset)) is not None
            }
            self._public_carousels[target.url] = (time.monotonic() + _CAROUSEL_TTL, choices)
            if len(self._public_carousels) > _CAROUSEL_LIMIT:
                self._public_carousels.popitem(last=False)
            return choices.get((item_id, kind, quality))

    async def _copy(self, url: str, path: Path, max_bytes: int) -> int:
        received = 0
        async with (
            self.extractor.http_request(),
            self.http.fetch_stream(
                url, max_bytes=max_bytes, validate_destination=validate_media_destination
            ) as response,
        ):
            with path.open("wb") as output:
                async for chunk in response.chunks:
                    received += len(chunk)
                    await asyncio.to_thread(output.write, chunk)
        return received

    @asynccontextmanager
    async def stream(self, spec: FetchSpec) -> AsyncGenerator[StreamResponse]:
        kind, item_id = spec.metadata.get("kind"), spec.metadata.get("item_id")
        is_collection = spec.metadata.get("is_collection")
        try:
            target = parse_url(spec.locator)
        except ValueError:
            raise PermanentJobError(
                "Invalid Instagram fetch specification", "instagram_fetch_invalid"
            ) from None
        limit = spec.max_bytes
        if (
            target.kind == "share"
            or not isinstance(item_id, str)
            or not isinstance(kind, str)
            or kind not in {"image", "video", "audio"}
            or not isinstance(is_collection, bool)
            or limit is None
            or limit <= 0
            or (spec.auth_profile is not None and spec.auth_profile.source_key != self.key)
        ):
            raise PermanentJobError(
                "Invalid Instagram fetch specification", "instagram_fetch_invalid"
            )
        choice = await self._choice(
            target, spec.auth_profile, item_id, kind, is_collection, spec.video_quality
        )
        if choice is None:
            raise PermanentJobError(
                "Instagram media is no longer available", "source_access_not_found"
            )
        try:
            if not choice.audio_url and not choice.extract_audio:
                async with (
                    self.extractor.http_request(),
                    self.http.fetch_stream(
                        choice.url, max_bytes=limit, validate_destination=validate_media_destination
                    ) as response,
                ):
                    yield StreamResponse(
                        spec.locator,
                        response.status_code,
                        response.content_type,
                        response.content_length,
                        response.chunks,
                    )
                return

            with tempfile.TemporaryDirectory(prefix="mybots-instagram-") as directory:
                tmp = Path(directory)
                video = tmp / "video"
                used = await self._copy(choice.url, video, limit)
                args = [
                    "-loglevel",
                    "error",
                    "-protocol_whitelist",
                    "file",
                    "-f",
                    "mov",
                    "-i",
                    str(video),
                ]
                if choice.audio_url:
                    remaining = limit - used
                    if remaining <= 0:
                        raise PermanentJobError(
                            "Instagram asset exceeds size limit", "asset_size_limit_exceeded"
                        )
                    audio = tmp / "audio"
                    await self._copy(choice.audio_url, audio, remaining)
                    args += [
                        "-protocol_whitelist",
                        "file",
                        "-f",
                        "mov",
                        "-i",
                        str(audio),
                        "-map",
                        "0:v:0",
                        "-map",
                        "1:a:0",
                        "-c",
                        "copy",
                    ]
                    output, mime = tmp / "media.mp4", "video/mp4"
                else:
                    args += ["-map", "0:a:0", "-c:a", "aac"]
                    output, mime = tmp / "media.m4a", "audio/mp4"
                try:
                    await self.ffmpeg.run([*args, str(output)], output=output)
                except FfmpegError:
                    raise PermanentJobError(
                        "Instagram media could not be prepared", "invalid_media"
                    ) from None
                size = output.stat().st_size
                if size > limit:
                    raise PermanentJobError(
                        "Instagram asset exceeds size limit", "asset_size_limit_exceeded"
                    )

                async def chunks() -> AsyncIterator[bytes]:
                    with output.open("rb") as file:
                        while chunk := await asyncio.to_thread(file.read, 65536):
                            yield chunk

                yield StreamResponse(spec.locator, 200, mime, size, chunks())
        except RetryableJobError:
            self._public_carousels.pop(target.url, None)
            raise
        except RemoteHttpStatusError as exc:
            self._public_carousels.pop(target.url, None)
            if exc.status_code == 403:
                raise RetryableJobError(
                    "Instagram media URL expired or was refused", "remote_http_retryable"
                ) from None
            if exc.status_code in {404, 410}:
                raise PermanentJobError(
                    "Instagram media is no longer available", "source_access_not_found"
                ) from None
            raise
