"""Bounded, unauthenticated YouTube HTML and text results."""

from __future__ import annotations

import hashlib
import json
import re
from typing import cast
from urllib.parse import urlsplit

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.core.types import JSONObject
from mybots.sources.models import ResolvedContent, ResolvedItem
from mybots.storage.http import RemoteHttpStatusError, SafeHttpClient, UnsafeDestinationError

VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_INITIAL_DATA = re.compile(
    r"""(?:\bytInitialData|window\s*\[\s*['"]ytInitialData['"]\s*\])\s*=\s*(?=\{)"""
)
_PAGE_LIMIT = 4 * 1024 * 1024


def unavailable() -> PermanentJobError:
    return PermanentJobError("YouTube page is unavailable", "source_access_not_found")


def sign_in_required() -> PermanentJobError:
    return PermanentJobError("YouTube requires sign-in", "source_access_auth_required")


def as_dict(value: object) -> dict[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def as_list(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def text(value: object, limit: int) -> str | None:
    field = as_dict(value)
    result = field.get("simpleText") or field.get("content")
    if not isinstance(result, str):
        result = "".join(
            part
            for run in as_list(field.get("runs"))
            if isinstance(part := as_dict(run).get("text"), str)
        )
    return result.replace("\x00", "").strip()[:limit].encode("utf-8", "replace").decode() or None


async def load_initial_data(
    http: SafeHttpClient, canonical: str, *, allow_redirects: bool = False
) -> dict[str, object]:
    started = False

    def validate_page(url: str) -> None:
        nonlocal started
        try:
            parts = urlsplit(url)
            if parts.hostname in {
                "accounts.google.com",
                "consent.youtube.com",
                "consent.google.com",
            } or parts.path.startswith(("/signin", "/sorry/")):
                raise sign_in_required()
            if (
                (not started or allow_redirects)
                and parts.scheme == "https"
                and parts.hostname in {"youtube.com", "www.youtube.com", "m.youtube.com"}
                and parts.username is None
                and parts.password is None
                and parts.port is None
                and "\\" not in url
            ):
                started = True
                return
        except ValueError:
            pass
        raise UnsafeDestinationError("Unexpected YouTube redirect")

    try:
        async with http.fetch_stream(
            canonical, max_bytes=_PAGE_LIMIT, validate_destination=validate_page
        ) as response:
            page = b"".join([part async for part in response.chunks]).decode("utf-8", "replace")
    except RemoteHttpStatusError as exc:
        if exc.status_code in {401, 403}:
            raise sign_in_required() from None
        if exc.status_code in {404, 410}:
            raise unavailable() from None
        if exc.status_code == 429:
            raise RetryableJobError(
                "YouTube rate limit", "source_access_rate_limited", exc.retry_after_seconds or 60
            ) from None
        raise
    except UnsafeDestinationError:
        raise unavailable() from None

    match = _INITIAL_DATA.search(page)
    if not match:
        raise unavailable()
    try:
        data, _ = json.JSONDecoder().raw_decode(page, match.end())
    except (ValueError, RecursionError):
        raise unavailable() from None
    return as_dict(data)


def text_result(
    canonical: str,
    identifier: str,
    kind: str,
    title: str,
    description: str,
    *,
    author: str | None = None,
) -> ResolvedContent:
    metadata: JSONObject = {"url": canonical, "content_kind": kind, "text_only": True}
    # Stored media rows are immutable, so edits and changed search results need a new ID.
    revision = hashlib.sha256(description.encode()).hexdigest()[:16]
    item = ResolvedItem(
        1, f"{kind}:{identifier}:{revision}", "unknown", title=title, metadata=metadata
    )
    return ResolvedContent(
        "youtube",
        canonical,
        identifier,
        "single",
        title=title,
        description=description,
        author=author,
        metadata=metadata,
        items=[item],
    )
