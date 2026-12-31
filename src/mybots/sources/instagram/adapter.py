"""Resolve Instagram links into shared media items and durable fetch intents."""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import cast
from urllib.parse import urlsplit

from mybots.core.errors import PermanentJobError, SourceNotSupportedError
from mybots.sources.fetch import FetchSpec
from mybots.sources.instagram.extractor import (
    MAX_ASSET_BYTES,
    MAX_ITEMS,
    MAX_TOTAL_BYTES,
    SOURCE_KEY,
    InstagramExtractor,
    choose_media,
    number,
    records,
    text,
)
from mybots.sources.instagram.urls import InstagramUrl, parse_url, validate_share_destination
from mybots.sources.models import (
    DownloadContext,
    MediaVariant,
    NormalizedSource,
    ResolvedContent,
    ResolvedItem,
)
from mybots.storage.http import RemoteHttpStatusError, SafeHttpClient, UnsafeDestinationError

_ACTIONS = {"auto", "all", "video", "image", "audio", "metadata_only"}


def entries(
    info: Mapping[str, object], target: InstagramUrl
) -> list[tuple[str, Mapping[str, object]]]:
    raw = info.get("entries")
    if not isinstance(raw, list):
        return [(target.external_id or "", info)]
    raw = cast(list[object], raw)
    if len(raw) > MAX_ITEMS:
        raise PermanentJobError(
            "Instagram collection exceeds the configured limit", "instagram_collection_limit"
        )
    result: list[tuple[str, Mapping[str, object]]] = []
    seen: set[str] = set()
    for row in records(raw):
        identifier = text(row, "id", 128)
        if identifier and identifier not in seen:
            seen.add(identifier)
            result.append((identifier, row))
    return result


class InstagramAdapter:
    key = SOURCE_KEY
    concurrency_key = "source:instagram"

    def __init__(self, extractor: InstagramExtractor, http: SafeHttpClient) -> None:
        self.extractor = extractor
        self.http = http

    def match(self, url: str) -> bool:
        try:
            parse_url(url)
        except ValueError:
            return False
        return True

    async def normalize(self, url: str) -> NormalizedSource:
        try:
            target = parse_url(url)
        except ValueError:
            raise SourceNotSupportedError(url) from None
        return NormalizedSource(
            target.url, target.url if target.external_id else None, target.external_id, self.key
        )

    async def _resolve_share(self, target: InstagramUrl) -> InstagramUrl:
        try:
            async with (
                self.extractor.http_request(),
                self.http.fetch_stream(
                    target.url, validate_destination=validate_share_destination
                ) as response,
            ):
                if urlsplit(response.url).path.startswith("/accounts/login"):
                    raise PermanentJobError(
                        "Instagram share requires sign-in", "source_access_auth_required"
                    )
                redirected = parse_url(response.url)
        except RemoteHttpStatusError as exc:
            if exc.status_code in {401, 403}:
                raise PermanentJobError(
                    "Instagram share requires sign-in", "source_access_auth_required"
                ) from None
            raise
        except (ValueError, UnsafeDestinationError):
            raise PermanentJobError(
                "Instagram share link is unavailable", "source_access_not_found"
            ) from None
        if redirected.kind == "share":
            raise PermanentJobError(
                "Instagram share link did not resolve", "source_access_not_found"
            )
        return redirected

    async def resolve(self, context: DownloadContext) -> ResolvedContent:
        action = context.action
        if action not in _ACTIONS:
            raise PermanentJobError("Unsupported Instagram action", "instagram_action_unsupported")
        try:
            target = parse_url(context.normalized_url)
        except ValueError:
            raise PermanentJobError("Invalid Instagram link", "source_not_supported") from None
        if target.kind == "share":
            target = await self._resolve_share(target)
        info, profile = await self.extractor.extract(
            target,
            preferred_profile_id=context.preferred_auth_profile_id,
            allow_cookies=context.allow_operator_auth,
        )
        is_collection = isinstance(info.get("entries"), list) or info.get("_type") == "playlist"
        if is_collection and target.kind != "p":
            raise PermanentJobError(
                "Instagram returned an unexpected collection", "source_access_not_found"
            )
        kind = "carousel" if is_collection else target.kind
        content_kind = "post" if kind in {"p", "tv"} else kind
        media_rows = entries(info, target)
        items: list[ResolvedItem] = []
        for identifier, row in media_rows:
            choice = choose_media(row, kind, action, context.video_quality)
            if choice is None:
                continue
            variants: list[MediaVariant] = []
            if action != "metadata_only":
                if choice.kind == "video" and not is_collection and profile is None:
                    self.extractor.remember_clip(target.url, context.video_quality, choice)
                # A file download must not reuse an iPhone conversion or replace it in cache.
                keep_video = context.as_document and choice.kind == "video"
                variants.append(
                    MediaVariant(
                        kind=choice.kind,
                        asset_role="audio" if choice.kind == "audio" else "original",
                        fetch_spec=FetchSpec(
                            SOURCE_KEY,
                            target.url,
                            "instagram_video_file" if keep_video else f"instagram_{choice.kind}",
                            metadata={
                                "item_id": identifier,
                                "kind": choice.kind,
                                "is_collection": is_collection,
                                **({"preserve_original": True} if keep_video else {}),
                            },
                            source_key=self.key,
                            max_bytes=MAX_ASSET_BYTES,
                            auth_profile=profile,
                        ).with_video_quality(choice.kind, context.video_quality),
                    )
                )
            items.append(
                ResolvedItem(
                    len(items) + 1,
                    identifier,
                    choice.kind,
                    title=text(row, "title", 1000),
                    duration_ms=int(number(row.get("duration")) * 1000) or None,
                    variants=variants,
                    metadata={"url": target.url, "content_kind": content_kind},
                )
            )
        if not items:
            raise PermanentJobError(
                "Instagram has no available media for this action",
                "source_audio_unavailable" if action == "audio" else "source_access_not_found",
            )
        timestamp = number(info.get("timestamp"))
        published_at = (
            datetime.fromtimestamp(timestamp, UTC) if 0 < timestamp < 4_102_444_800 else None
        )
        entry_count = len(media_rows)
        if isinstance(raw_entries := info.get("entries"), list):
            entry_count = len(cast(list[object], raw_entries))
        return ResolvedContent(
            self.key,
            target.url,
            target.external_id,
            "collection" if is_collection else "single",
            title=text(info, "title", 1000),
            description=text(info, "description", 4000),
            author=text(info, "uploader") or text(info, "channel"),
            published_at=published_at,
            items=items,
            metadata={
                "content_kind": content_kind,
                "entry_count": entry_count,
                "skipped_item_count": entry_count - len(items),
            },
            collection_kind="carousel",
            max_total_bytes=MAX_TOTAL_BYTES,
            auth_profile=profile,
        )
