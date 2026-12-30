"""One public YouTube search page, returning links without fetching individual videos."""

import hashlib
import re
from collections.abc import Iterator
from typing import cast
from urllib.parse import parse_qs, urlencode

from mybots.core.errors import PermanentJobError
from mybots.sources.models import ResolvedContent
from mybots.sources.youtube.public_page import (
    VIDEO_ID,
    as_dict,
    as_list,
    load_initial_data,
    sign_in_required,
    text,
    text_result,
    unavailable,
)
from mybots.storage.http import SafeHttpClient


def canonical_search(query: str) -> tuple[str, str, str]:
    terms = parse_qs(query, keep_blank_values=True, errors="strict").get("search_query", [])
    if len(terms) != 1:
        raise ValueError("A single search query is required")
    term = terms[0].strip()
    if not 1 <= len(term) <= 150 or not term.isprintable():
        raise ValueError("Invalid YouTube search query")
    canonical = "https://www.youtube.com/results?" + urlencode({"search_query": term})
    return "search", hashlib.sha256(canonical.encode()).hexdigest()[:32], canonical


def _primary_videos(data: dict[str, object]) -> Iterator[dict[str, object]]:
    # Only direct video results, never videos nested inside ads, shelves or sidebars.
    contents = as_dict(data.get("contents"))
    columns = as_dict(
        contents.get("twoColumnSearchResultsRenderer")
        or contents.get("singleColumnSearchResultsRenderer")
    )
    primary = as_dict(columns.get("primaryContents")) or columns or contents
    sections = as_dict(primary.get("sectionListRenderer")).get("contents")
    if not isinstance(sections, list):
        if "signInPromoRenderer" in contents or "signInPromoRenderer" in primary:
            raise sign_in_required()
        raise unavailable()
    for section in cast(list[object], sections):
        items = as_dict(as_dict(section).get("itemSectionRenderer"))
        for entry in as_list(items.get("contents")):
            row = as_dict(entry)
            if "signInPromoRenderer" in row:
                raise sign_in_required()
            if video := as_dict(row.get("videoRenderer")):
                yield video


def _excluded(video: dict[str, object]) -> bool:
    if video.get("isPlayable") is False or any(
        video.get(key)
        for key in ("isLive", "isLiveNow", "isUpcoming", "isAd", "isSponsored", "isMembersOnly")
    ):
        return True
    if any(key in video for key in ("upcomingEventData", "adSlotRenderer", "unplayableText")):
        return True
    for badge in as_list(video.get("badges")):
        marker = as_dict(as_dict(badge).get("metadataBadgeRenderer"))
        if marker.get("style") in (
            "BADGE_STYLE_TYPE_LIVE_NOW",
            "BADGE_STYLE_TYPE_AD",
            "BADGE_STYLE_TYPE_MEMBERS_ONLY",
        ) or str(marker.get("label", "")).casefold() in (
            "live",
            "live now",
            "в эфире",
            "трансляция",
            "реклама",
            "ad",
            "sponsored",
        ):
            return True
    for overlay in as_list(video.get("thumbnailOverlays")):
        marker = as_dict(as_dict(overlay).get("thumbnailOverlayTimeStatusRenderer"))
        if marker.get("style") in ("LIVE", "UPCOMING", "PREMIERE"):
            return True
    return False


async def resolve_search(
    http: SafeHttpClient, canonical: str, identifier: str, action: str
) -> ResolvedContent:
    if action not in {"auto", "all", "metadata_only"}:
        raise PermanentJobError("Search returns video links only", "no_matching_media")
    hits = await search_hits(http, canonical)
    rows = [f"{i}. {title}\n{url}" for i, (title, url) in enumerate(hits, 1)]
    if rows:
        rows.append("Пришлите ссылку на нужное видео, чтобы скачать его.")
    else:
        rows.append("Подходящих видео не нашлось. Попробуйте уточнить запрос.")
    return text_result(canonical, identifier, "search", "Поиск на YouTube", "\n\n".join(rows))


async def search_hits(http: SafeHttpClient, canonical: str) -> list[tuple[str, str]]:
    data = await load_initial_data(http, canonical)
    ids: set[str] = set()
    titles: set[str] = set()
    rows: list[tuple[str, str]] = []
    for video in _primary_videos(data):
        video_id = video.get("videoId")
        if (
            not isinstance(video_id, str)
            or not VIDEO_ID.fullmatch(video_id)
            or video_id in ids
            or _excluded(video)
        ):
            continue
        title = " ".join((text(video.get("title"), 200) or "").split())
        title = re.sub(r"(?i)\b(?:https?://|www\.)\S+", "", title).strip()
        if not title or title.casefold() in titles:
            continue
        ids.add(video_id)
        titles.add(title.casefold())
        rows.append((title, f"https://youtu.be/{video_id}"))
        if len(rows) == 5:
            break
    return rows
