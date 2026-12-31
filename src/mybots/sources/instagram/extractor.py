"""Translate the pinned yt-dlp Instagram extractors into bounded media choices."""

import re
from asyncio import Lock, sleep
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import cast

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.downloads.quality import VideoQuality
from mybots.sources.access.models import (
    AuthProfileRef,
    FailureScope,
    SourceAccessFailure,
    SourceAccessFailureKind,
    SourceAuthPolicy,
)
from mybots.sources.access.service import SourceAccessService
from mybots.sources.backends.yt_dlp import (
    YtDlpExecutionError,
    YtDlpOutputLimitError,
    YtDlpRunner,
    YtDlpTimeoutError,
)
from mybots.sources.instagram.urls import InstagramUrl, validate_media_destination
from mybots.storage.http import RemoteHttpStatusError, SafeHttpError, parse_retry_after

SOURCE_KEY = "instagram"
MAX_ITEMS = 20
MAX_ASSET_BYTES = 1_900_000_000
MAX_TOTAL_BYTES = 2_000_000_000
_IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "webp", "avif"}
_RETRY_AFTER = re.compile(r"\bretry-after:[ \t]*([^\r\n]+)", re.IGNORECASE)
_RATE_LIMIT_FALLBACK = 60.0


def classify_error(error: Exception, *, authenticated: bool = False) -> Exception:
    kind = SourceAccessFailureKind
    if isinstance(error, (YtDlpTimeoutError, OSError)):
        return SourceAccessFailure(
            kind.NETWORK,
            "Instagram connection failed",
            scope=FailureScope.TRANSPORT,
            retryable=True,
        )
    if isinstance(error, YtDlpOutputLimitError):
        return PermanentJobError(
            "Instagram metadata exceeds the configured limit", "instagram_metadata_limit"
        )
    if not isinstance(error, YtDlpExecutionError):
        return error
    message = error.stderr.lower()
    if any(value in message for value in ("captcha", "checkpoint_required", "challenge_required")):
        return SourceAccessFailure(
            kind.CHALLENGE_REQUIRED,
            "Instagram requires an account check",
            scope=FailureScope.PROFILE if authenticated else FailureScope.SOURCE,
        )
    if any(
        value in message
        for value in (
            "http error 429",
            "too many requests",
            "please wait a few minutes",
            "exceeded the rate-limit",
            "exceeded the rate limit",
        )
    ):
        hint = _RETRY_AFTER.search(error.stderr)
        return SourceAccessFailure(
            kind.RATE_LIMITED,
            "Instagram rate limit",
            scope=FailureScope.SOURCE,
            retryable=True,
            cooldown_seconds=parse_retry_after(hint[1] if hint else None) or _RATE_LIMIT_FALLBACK,
        )
    if any(
        value in message
        for value in (
            "http error 404",
            "http error 410",
            "no longer available",
            "has been removed",
            "does not exist",
            "story has expired",
        )
    ):
        return SourceAccessFailure(
            kind.NOT_FOUND, "Instagram content is unavailable", scope=FailureScope.CONTENT
        )
    if any(
        value in message
        for value in ("private account", "private post", "is private", "who follow this account")
    ):
        return SourceAccessFailure(
            kind.PRIVATE_OR_RESTRICTED,
            "Instagram content is private or restricted",
            scope=FailureScope.CONTENT if authenticated else FailureScope.PROFILE,
        )
    if "restricted video" in message:
        return SourceAccessFailure(
            kind.PRIVATE_OR_RESTRICTED,
            "Instagram content is restricted",
            scope=FailureScope.CONTENT,
        )
    if any(
        value in message
        for value in (
            "login",
            "log in",
            "logged-in",
            "cookies are no longer valid",
            "content is unreachable",
            "http error 401",
        )
    ):
        return SourceAccessFailure(
            kind.AUTH_EXPIRED if authenticated else kind.AUTH_REQUIRED,
            "Instagram sign-in is required",
        )
    if any(
        value in message
        for value in (
            "timed out",
            "connection",
            "unable to download",
            "http error 5",
            "temporary failure",
        )
    ):
        return SourceAccessFailure(
            kind.NETWORK,
            "Instagram connection failed",
            scope=FailureScope.TRANSPORT,
            retryable=True,
        )
    return SourceAccessFailure(
        kind.PERMANENT_REMOTE,
        "Instagram did not return available media",
        scope=FailureScope.CONTENT,
    )


def records(value: object) -> list[Mapping[str, object]]:
    if not isinstance(value, list):
        return []
    return [
        cast(Mapping[str, object], row)
        for row in cast(list[object], value)
        if isinstance(row, dict)
    ]


def text(row: Mapping[str, object], key: str, limit: int = 255) -> str | None:
    value = row.get(key)
    return value.strip()[:limit] or None if isinstance(value, str) else None


def number(value: object) -> float:
    if isinstance(value, (int, float)) and 0 < value < 1e12:
        return float(value)
    return 0


def media_url(row: Mapping[str, object], key: str = "url") -> str | None:
    url = row.get(key)
    if isinstance(url, str):
        try:
            validate_media_destination(url)
        except SafeHttpError:
            return None
        return url
    return None


@dataclass(frozen=True, slots=True)
class MediaChoice:
    url: str
    kind: str
    audio_url: str | None = None
    extract_audio: bool = False


def choose_media(
    info: Mapping[str, object], kind: str, action: str, preset: VideoQuality = VideoQuality.MEDIUM
) -> MediaChoice | None:
    formats = [
        row
        for row in records(info.get("formats"))
        if not row.get("fragments")
        and row.get("protocol") in {None, "https"}
        and number(row.get("filesize") or row.get("filesize_approx")) <= MAX_ASSET_BYTES
    ]
    if not formats and not info.get("formats") and media_url(info):
        formats = [info]
    videos: list[tuple[tuple[float, float, float], str, bool]] = []
    audio: list[tuple[float, str]] = []
    for row in formats:
        url = media_url(row)
        if url is None or row.get("ext") in _IMAGE_EXTENSIONS:
            continue
        if row.get("vcodec") == "none":
            if row.get("acodec") not in {None, "none"}:
                audio.append((number(row.get("abr") or row.get("tbr")), url))
        else:
            quality = (number(row.get("height")), number(row.get("width")), number(row.get("tbr")))
            videos.append((quality, url, row.get("acodec") != "none"))

    if action == "audio":
        if audio:
            return MediaChoice(max(audio)[1], "audio")
        with_sound = [(quality, url) for quality, url, sound in videos if sound]
        return MediaChoice(max(with_sound)[1], "audio", extract_audio=True) if with_sound else None
    if videos and action != "image":
        # At equal quality keep the original muxed file. Merge only when it adds
        # available quality or preserves audio from a separate stream.
        has_sound = any(item[2] for item in videos)
        ranked = [
            (preset.rank(quality[1], quality[0]), sound, quality[2], url)
            for quality, url, sound in videos
            if sound or audio or not has_sound
        ]
        _, sound, _, url = max(ranked)
        return MediaChoice(url, "video", max(audio)[1] if not sound and audio else None)
    if videos or kind not in {"p", "carousel"} or action == "video":
        return None

    # For photo posts yt-dlp exposes the original image renditions as thumbnails.
    if (
        info.get("formats")
        or info.get("media_type") in {2, "video"}
        or info.get("vcodec") not in {None, "none"}
    ):
        return None
    images: list[tuple[float, int, str]] = []
    for index, row in enumerate(records(info.get("thumbnails"))):
        if url := media_url(row):
            images.append((number(row.get("width")) * number(row.get("height")), index, url))
    url = max(images)[2] if images else media_url(info, "thumbnail")
    if url is None and info.get("ext") in _IMAGE_EXTENSIONS:
        url = media_url(info)
    return MediaChoice(url, "image") if url else None


class InstagramExtractor:
    def __init__(
        self,
        runner: YtDlpRunner,
        access: SourceAccessService | None = None,
        *,
        min_interval_seconds: float = 0.0,
    ) -> None:
        self.runner = runner
        self.access = access
        self._interval = min_interval_seconds
        self._next_start = 0.0
        self._start_lock = Lock()
        self._public_clips: dict[tuple[str, VideoQuality], tuple[float, MediaChoice]] = {}

    def remember_clip(self, url: str, quality: VideoQuality, choice: MediaChoice) -> None:
        # Signed URLs only live in this process. A retry always resolves afresh.
        if len(self._public_clips) >= 32:
            self._public_clips.pop(next(iter(self._public_clips)))
        self._public_clips[url, quality] = (monotonic() + 15, choice)

    def take_clip(self, url: str, quality: VideoQuality) -> MediaChoice | None:
        cached = self._public_clips.pop((url, quality), None)
        return cached[1] if cached and cached[0] > monotonic() else None

    async def _before_request(self, *, cooldown_checked: bool = False) -> None:
        """Space starts across refreshes, extraction attempts and direct HTTP calls."""
        async with self._start_lock:
            while (delay := self._next_start - monotonic()) > 0:
                await sleep(delay)
                # Another request may have been limited while this one waited.
                cooldown_checked = False
            if self.access is not None and not cooldown_checked:
                await self.access.check_source_cooldown(SOURCE_KEY)
            self._next_start = monotonic() + self._interval

    @asynccontextmanager
    async def http_request(self) -> AsyncGenerator[None]:
        """Apply the same durable cooldown to share redirects and media requests."""
        await self._before_request()
        try:
            yield
        except RemoteHttpStatusError as exc:
            if exc.status_code != 429:
                raise
            delay = exc.retry_after_seconds or _RATE_LIMIT_FALLBACK
            if self.access is not None:
                delay = await self.access.record_source_rate_limit(SOURCE_KEY, delay)
            raise RetryableJobError(
                "Instagram rate limit", "source_access_rate_limited", retry_after_seconds=delay
            ) from None

    async def extract(
        self,
        target: InstagramUrl,
        profile: AuthProfileRef | None = None,
        preferred_profile_id: str | None = None,
        *,
        allow_cookies: bool = False,
    ) -> tuple[Mapping[str, object], AuthProfileRef | None]:
        async def attempt(cookies: Path | None) -> Mapping[str, object]:
            await self._before_request(cooldown_checked=True)
            try:
                return await self.runner.extract(
                    target.url,
                    cookies_file=cookies,
                    extractors=("instagram:story",) if target.kind == "story" else ("instagram",),
                    allow_missing_formats=True,
                )
            except Exception as exc:
                mapped = classify_error(exc, authenticated=cookies is not None)
                if mapped is exc:
                    raise
                raise mapped from None

        cookie_only = target.kind == "story" or profile is not None
        if cookie_only and not allow_cookies:
            raise SourceAccessFailure(
                SourceAccessFailureKind.AUTH_REQUIRED, "Instagram sign-in is required"
            )
        if self.access is not None:
            policy = SourceAuthPolicy.ANONYMOUS_ONLY
            if allow_cookies:
                policy = (
                    SourceAuthPolicy.COOKIE_POOL_ONLY
                    if cookie_only
                    else SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL
                )
            return await self.access.execute_access(
                SOURCE_KEY,
                policy,
                attempt,
                preferred_profile_id=profile.profile_id if profile else preferred_profile_id,
                persist_source_cooldown=True,
            )
        if cookie_only:
            raise SourceAccessFailure(
                SourceAccessFailureKind.AUTH_REQUIRED, "Instagram sign-in is required"
            )
        return await attempt(None), None
