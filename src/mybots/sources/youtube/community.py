"""Public YouTube Community posts, read from the requested page without a session."""

from __future__ import annotations

import hashlib
import re
from html import unescape
from typing import cast
from urllib.parse import urlsplit

from mybots.config import YoutubeSettings
from mybots.core.errors import PermanentJobError
from mybots.core.types import JSONObject
from mybots.sources.fetch import FetchSpec
from mybots.sources.models import MediaVariant, ResolvedContent, ResolvedItem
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

_TITLE = "YouTube Community"


def _find_post(data: dict[str, object], post_id: str) -> dict[str, object]:
    stack: list[object] = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(cast(list[object], node))
            continue
        for key, value in as_dict(node).items():
            if key in {"backstagePostRenderer", "postRenderer", "postViewModel"}:
                post = as_dict(value)
                if post.get("postId") == post_id:
                    return post
            elif isinstance(value, (dict, list)):
                stack.append(cast(object, value))
    raise unavailable()


def _image_url(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 8192:
        return None
    url = unescape(value)
    if url.startswith("//"):
        url = "https:" + url
    try:
        parts = urlsplit(url)
        if (
            parts.scheme == "https"
            and parts.hostname
            and parts.hostname.endswith((".ggpht.com", ".googleusercontent.com", ".ytimg.com"))
            and parts.username is None
            and parts.password is None
            and parts.port is None
            and parts.path.strip("/")
            and not re.search(r"[\x00-\x20\\]", url)
        ):
            return url
    except ValueError:
        pass
    return None


def _largest_image(data: object) -> str:
    node = as_dict(data)
    renderer = as_dict(node.get("backstageImageRenderer") or node.get("imageRenderer")) or node
    image = as_dict(renderer.get("image") or renderer.get("thumbnail")) or renderer
    best: str | None = None
    best_area = -1
    for candidate in as_list(image.get("thumbnails") or image.get("sources")):
        thumb = as_dict(candidate)
        url = _image_url(thumb.get("url"))
        width, height = thumb.get("width"), thumb.get("height")
        area = width * height if isinstance(width, int) and isinstance(height, int) else 0
        if url and area >= best_area:
            best_area, best = area, url
    if not best:
        raise unavailable()
    return best


def _attachment_text(attachment: dict[str, object]) -> str | None:
    # A shared video can be a long broadcast. Keep the post and link to the
    # video without following arbitrary navigation endpoints or starting a second job.
    if "videoRenderer" in attachment:
        video_id = as_dict(attachment["videoRenderer"]).get("videoId")
        if not isinstance(video_id, str) or not VIDEO_ID.fullmatch(video_id):
            raise unavailable()
        return f"https://www.youtube.com/watch?v={video_id}"
    if "pollRenderer" in attachment:
        choices = as_list(as_dict(attachment["pollRenderer"]).get("choices"))
        return "\n".join(
            f"• {label}"
            for choice in choices[:10]
            if (label := text(as_dict(choice).get("text"), 255))
        )
    return None


def _images(attachment: dict[str, object], limit: int) -> list[str]:
    if not attachment:
        return []
    multi = attachment.get("postMultiImageRenderer") or attachment.get("multiImageRenderer")
    if multi is None:
        return [_largest_image(attachment)]
    images = as_list(as_dict(multi).get("images"))
    if not images:
        raise unavailable()
    if len(images) > limit:
        raise PermanentJobError("YouTube post exceeds image limit", "youtube_playlist_limit")
    return [_largest_image(image) for image in images]


async def resolve_post(
    http: SafeHttpClient, settings: YoutubeSettings, canonical: str, post_id: str, action: str
) -> ResolvedContent:
    if action in {"video", "audio"}:
        raise PermanentJobError("No matching YouTube post media", "no_matching_media")
    data = await load_initial_data(http, canonical, allow_redirects=True)
    post = _find_post(data, post_id)
    if post.get("isMembersOnly") is True or post.get("sponsorsOnlyBadge"):
        raise sign_in_required()
    description = text(post.get("contentText") or post.get("content"), 4000)
    author = text(post.get("authorText") or post.get("author"), 255)
    attachment = as_dict(post.get("backstageAttachment") or post.get("attachment"))
    extra = _attachment_text(attachment)
    if extra is not None:
        description = "\n\n".join(part for part in (description, extra) if part)
        urls = []
    else:
        urls = _images(attachment, settings.max_playlist_items)
    if not urls:
        if not description:
            raise unavailable()
        if action == "image":
            raise PermanentJobError("YouTube post has no images", "no_matching_media")
        return text_result(canonical, post_id, "post", _TITLE, description, author=author)

    metadata: JSONObject = {"url": canonical, "content_kind": "post", "text_only": False}
    items: list[ResolvedItem] = []
    for position, url in enumerate(urls, 1):
        variants: list[MediaVariant] = []
        if action != "metadata_only":
            spec = FetchSpec(
                "safe_http",
                url,
                "youtube_post_image",
                source_key="youtube",
                max_bytes=min(http.max_bytes, settings.max_asset_bytes),
            )
            variants.append(MediaVariant(kind="image", asset_role="original", fetch_spec=spec))
        # Media rows are immutable by external ID. Edited posts need their own revision.
        identity = urlsplit(url).path + "\n" + (description or "")
        revision = hashlib.sha256(identity.encode()).hexdigest()[:16]
        items.append(
            ResolvedItem(
                position,
                f"post:{post_id}:{position}:{revision}",
                "image",
                title=_TITLE,
                variants=variants,
                metadata=metadata,
            )
        )
    return ResolvedContent(
        "youtube",
        canonical,
        post_id,
        "collection" if len(items) > 1 else "single",
        title=_TITLE,
        description=description,
        author=author,
        items=items,
        metadata=metadata,
        collection_kind="carousel",
        max_total_bytes=settings.max_total_bytes_per_item,
    )
