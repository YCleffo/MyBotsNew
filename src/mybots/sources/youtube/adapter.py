"""YouTube URL identity and metadata resolution; binary acquisition is shared."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

from mybots.config import YoutubeSettings
from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.downloads.quality import VideoQuality
from mybots.sources.access.models import AuthProfileRef, SourceAuthPolicy
from mybots.sources.access.service import SourceAccessService
from mybots.sources.backends.yt_dlp import YtDlpRunner
from mybots.sources.fetch import FetchSpec
from mybots.sources.models import (
    DownloadContext,
    MediaVariant,
    NormalizedSource,
    ResolvedContent,
    ResolvedItem,
)
from mybots.sources.youtube.classifier import classify_youtube_error
from mybots.sources.youtube.community import resolve_post
from mybots.sources.youtube.format_policy import YouTubeFormatPolicy
from mybots.sources.youtube.public_page import VIDEO_ID
from mybots.sources.youtube.search import canonical_search, resolve_search
from mybots.storage.http import SafeHttpClient

_PLAYLIST_ID = re.compile(r"^[A-Za-z0-9_-]{2,128}$")
_POST_ID = re.compile(r"^[A-Za-z0-9_-]{3,128}$")
_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}
_ACTIONS = {"auto", "video", "audio", "image", "all", "metadata_only"}


def _canonical(url: str) -> tuple[str, str, str]:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in _HOSTS:
        raise ValueError("unsupported YouTube URL")
    if parsed.username is not None or parsed.password is not None or parsed.port is not None:
        raise ValueError("unsupported YouTube URL")
    parts = [part for part in parsed.path.split("/") if part]
    if parsed.hostname != "youtu.be" and parts == ["results"]:
        return canonical_search(parsed.query)
    query = parse_qs(parsed.query)
    kind = "video"
    identifier = ""
    if parsed.hostname == "youtu.be" and len(parts) == 1:
        identifier = parts[0]
    elif parts == ["watch"]:
        identifier = query.get("v", [""])[0]
    elif len(parts) == 2 and parts[0] in {"shorts", "live"}:
        identifier = parts[1]
    elif parts == ["playlist"]:
        kind = "playlist"
        identifier = query.get("list", [""])[0]
    elif parsed.hostname != "youtu.be":
        if len(parts) == 2 and parts[0] == "post":
            identifier = parts[1]
        elif (
            parts in (["community"], ["posts"])
            or (
                len(parts) == 3
                and parts[0] == "channel"
                and parts[2] in {"community", "posts"}
                and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", parts[1])
            )
            or (
                len(parts) == 2
                and parts[1] in {"community", "posts"}
                and re.fullmatch(r"@[\w.-]{1,128}", parts[0])
            )
        ) and len(query.get("lb", [])) == 1:
            identifier = query["lb"][0]
        if _POST_ID.fullmatch(identifier):
            return "post", identifier, f"https://www.youtube.com/post/{identifier}"
    if kind == "video" and VIDEO_ID.fullmatch(identifier):
        return kind, identifier, f"https://www.youtube.com/watch?v={identifier}"
    if kind == "playlist" and _PLAYLIST_ID.fullmatch(identifier):
        return kind, identifier, f"https://www.youtube.com/playlist?list={identifier}"
    raise ValueError("unsupported YouTube URL")


def _date(value: Any) -> datetime | None:
    if isinstance(value, str) and re.fullmatch(r"\d{8}", value):
        try:
            return datetime.strptime(value, "%Y%m%d").replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


def _thumbnail(info: dict[str, Any]) -> str | None:
    candidates = info.get("thumbnails")
    if isinstance(candidates, list):
        for entry in reversed(cast(list[Any], candidates)):
            if isinstance(entry, dict):
                thumb = cast(dict[str, Any], entry)
                url = thumb.get("url")
                if isinstance(url, str):
                    return url
    value = info.get("thumbnail")
    return value if isinstance(value, str) else None


class YouTubeAdapter:
    key = "youtube"
    auth_policy = SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL

    def __init__(
        self,
        runner: YtDlpRunner,
        settings: YoutubeSettings,
        access_service: SourceAccessService | None = None,
        *,
        http_client: SafeHttpClient | None = None,
    ) -> None:
        self.runner = runner
        self.settings = settings
        self.access_service = access_service
        self.http = http_client or SafeHttpClient()

    def match(self, url: str) -> bool:
        if not self.settings.enabled:
            return False
        try:
            _canonical(url)
            return True
        except ValueError:
            return False

    async def normalize(self, url: str) -> NormalizedSource:
        _kind, external_id, canonical = _canonical(url)
        return NormalizedSource(canonical, canonical, external_id, self.key)

    def _item(
        self,
        info: dict[str, Any],
        position: int,
        action: str,
        auth_profile: AuthProfileRef | None = None,
        quality: VideoQuality = VideoQuality.MEDIUM,
    ) -> ResolvedItem | None:
        external_id = info.get("id")
        if not isinstance(external_id, str) or not VIDEO_ID.fullmatch(external_id):
            return None
        if info.get("is_live") is True or info.get("live_status") == "is_live":
            raise PermanentJobError(
                "Active YouTube live is unsupported", "youtube_active_live_not_supported"
            )
        url = f"https://www.youtube.com/watch?v={external_id}"
        thumbnail = _thumbnail(info)
        kind = "audio" if action == "audio" else "image" if action == "image" else "video"
        duration = info.get("duration")
        duration_ms = int(duration * 1000) if isinstance(duration, (int, float)) else None
        metadata: dict[str, Any] = {
            "url": url,
            "channel_id": str(info.get("channel_id") or "")[:128],
            "thumbnail": thumbnail,
            "is_live": bool(info.get("is_live")),
            "was_live": bool(info.get("was_live") or info.get("live_status") == "was_live"),
            "published_at": str(info.get("upload_date") or "")[:8],
        }
        variants: list[MediaVariant] = []
        if action != "metadata_only":
            if action == "image":
                if not thumbnail:
                    raise PermanentJobError(
                        "YouTube thumbnail unavailable", "youtube_thumbnail_unavailable"
                    )
                spec = FetchSpec(
                    "yt_dlp",
                    url,
                    "youtube_thumbnail",
                    metadata={"acquisition_mode": "thumbnail"},
                    max_bytes=self.settings.max_asset_bytes,
                    auth_profile=auth_profile,
                    source_key=self.key,
                )
            else:
                mode = "audio" if action == "audio" else "video"
                selector = YouTubeFormatPolicy.select(
                    info, mode, self.settings.max_asset_bytes, quality
                )
                spec = FetchSpec(
                    "yt_dlp",
                    url,
                    f"youtube_{mode}",
                    metadata={"acquisition_mode": mode, "format_selector": selector},
                    max_bytes=self.settings.max_asset_bytes,
                    auth_profile=auth_profile,
                    source_key=self.key,
                )
            variants.append(
                MediaVariant(
                    kind=kind,
                    asset_role="thumbnail"
                    if kind == "image"
                    else "audio"
                    if kind == "audio"
                    else "original",
                    fetch_spec=spec.with_video_quality(kind, quality),
                )
            )
        return ResolvedItem(
            position,
            external_id,
            kind,
            title=str(info.get("title") or "")[:1000] or None,
            duration_ms=duration_ms,
            thumbnail=thumbnail,
            variants=variants,
            metadata=metadata,
        )

    async def resolve(self, context: DownloadContext) -> ResolvedContent:
        action = context.action
        if action not in _ACTIONS:
            raise PermanentJobError("Unsupported YouTube action", "youtube_action_unsupported")
        try:
            kind, external_id, canonical = _canonical(context.normalized_url)
        except ValueError as exc:
            raise PermanentJobError("Invalid YouTube URL", "youtube_url_invalid") from exc

        if kind in {"post", "search"}:
            if self.access_service is not None:
                await self.access_service.check_source_cooldown(self.key)
            try:
                if kind == "post":
                    return await resolve_post(
                        self.http, self.settings, canonical, external_id, action
                    )
                return await resolve_search(self.http, canonical, external_id, action)
            except RetryableJobError as exc:
                if self.access_service is not None and exc.code == "source_access_rate_limited":
                    await self.access_service.record_source_rate_limit(
                        self.key, exc.retry_after_seconds
                    )
                raise

        async def _do_extract(cookies_path: Path | None) -> dict[str, Any]:
            try:
                return await self.runner.extract(
                    canonical,
                    playlist_end=self.settings.max_playlist_items + 1
                    if kind == "playlist"
                    else None,
                    cookies_file=cookies_path,
                )
            except Exception as exc:
                raise classify_youtube_error(exc, authenticated=cookies_path is not None) from exc

        used_profile: AuthProfileRef | None = None
        if self.access_service is not None:
            info, used_profile = await self.access_service.execute_access(
                self.key,
                self.auth_policy
                if context.allow_operator_auth
                else SourceAuthPolicy.ANONYMOUS_ONLY,
                _do_extract,
                preferred_profile_id=context.preferred_auth_profile_id,
                persist_source_cooldown=True,
            )
        else:
            info = await _do_extract(None)

        if kind == "playlist":
            raw = info.get("entries")
            if not isinstance(raw, list):
                raise PermanentJobError("YouTube playlist is empty", "youtube_playlist_empty")
            items: list[ResolvedItem] = []
            skipped = 0
            for entry in cast(list[Any], raw):
                if not isinstance(entry, dict):
                    skipped += 1
                    continue
                entry_data = cast(dict[str, Any], entry)
                if entry_data.get("availability") in {"private", "unavailable"}:
                    skipped += 1
                    continue
                try:
                    item = self._item(
                        entry_data,
                        len(items) + 1,
                        action,
                        auth_profile=used_profile,
                        quality=context.video_quality,
                    )
                except PermanentJobError as exc:
                    if exc.code == "youtube_active_live_not_supported":
                        skipped += 1
                        continue
                    raise
                if item is None:
                    skipped += 1
                    continue
                items.append(item)
                if len(items) > self.settings.max_playlist_items:
                    raise PermanentJobError(
                        "YouTube playlist exceeds item cap", "youtube_playlist_limit"
                    )
            if not items:
                raise PermanentJobError("YouTube playlist is empty", "youtube_playlist_empty")
            return ResolvedContent(
                self.key,
                canonical,
                external_id,
                "collection",
                title=str(info.get("title") or "")[:1000] or None,
                description=str(info.get("description") or "")[:4000] or None,
                author=str(info.get("uploader") or info.get("channel") or "")[:255] or None,
                metadata={"skipped_item_count": min(skipped, self.settings.max_playlist_items + 1)},
                items=items,
                collection_kind="playlist",
                max_total_bytes=self.settings.max_total_bytes_per_item,
                auth_profile=used_profile,
            )
        item = self._item(info, 1, action, auth_profile=used_profile, quality=context.video_quality)
        if item is None:
            raise PermanentJobError("YouTube video is unavailable", "youtube_unavailable")
        return ResolvedContent(
            self.key,
            canonical,
            external_id,
            "single",
            title=item.title,
            description=str(info.get("description") or "")[:4000] or None,
            author=str(info.get("uploader") or info.get("channel") or "")[:255] or None,
            published_at=_date(info.get("upload_date")),
            metadata=item.metadata,
            items=[item],
            max_total_bytes=self.settings.max_total_bytes_per_item,
            auth_profile=used_profile,
        )
