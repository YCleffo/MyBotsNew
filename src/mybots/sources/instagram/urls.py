"""Supported Instagram links and redirect destinations."""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from mybots.storage.http import UnsafeDestinationError

_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com", "instagr.am", "www.instagr.am"}
_POST = re.compile(
    r"/(?:[A-Za-z0-9_.]{1,30}/)?(?P<kind>p|reel|reels|tv)/(?P<id>[A-Za-z0-9_-]{1,64})"
    r"(?:/embed(?:/captioned)?)?/?"
)
_STORY = re.compile(r"/stories/(?P<user>[A-Za-z0-9_.]{1,30})/(?P<id>[0-9]{1,30})/?")
_SHARE = re.compile(r"/share/(?:(?:p|reel|reels)/)?[A-Za-z0-9_-]{3,128}/?")


def reserved_host(hostname: str) -> bool:
    host = hostname.lower().rstrip(".")
    return any(
        host == root or host.endswith("." + root)
        for root in ("instagram.com", "instagr.am", "cdninstagram.com")
    )


def validate_unscoped_destination(url: str) -> None:
    """Keep unsolicited links and redirects out of the Instagram request budget."""
    if reserved_host(urlsplit(url).hostname or ""):
        raise UnsafeDestinationError("Use a supported Instagram post URL")


@dataclass(frozen=True, slots=True)
class InstagramUrl:
    kind: str
    url: str
    external_id: str | None


def _safe_hostname(url: str) -> str:
    if any(ord(char) <= 32 or char == "\\" for char in url):
        raise ValueError("Invalid Instagram URL")
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.hostname is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port is not None
    ):
        raise ValueError("Invalid Instagram URL")
    return parsed.hostname


def parse_url(url: str) -> InstagramUrl:
    host = _safe_hostname(url)
    if host not in _HOSTS:
        raise ValueError("Unsupported Instagram host")
    path = urlsplit(url).path
    if _SHARE.fullmatch(path):
        return InstagramUrl("share", f"https://{host}{path.rstrip('/')}/", None)
    if post := _POST.fullmatch(path):
        kind, identifier = post["kind"], post["id"]
        if path.startswith(("/share/", "/stories/", "/explore/")):
            raise ValueError("Unsupported Instagram path")
        kind = "reel" if kind == "reels" else kind
        return InstagramUrl(kind, f"https://www.instagram.com/{kind}/{identifier}/", identifier)
    if (story := _STORY.fullmatch(path)) and story["user"].lower() != "highlights":
        user, identifier = story["user"].lower(), story["id"]
        return InstagramUrl(
            "story", f"https://www.instagram.com/stories/{user}/{identifier}/", identifier
        )
    raise ValueError("Unsupported Instagram path")


def validate_share_destination(url: str) -> None:
    try:
        if urlsplit(url).scheme == "https" and _safe_hostname(url) in _HOSTS:
            return
    except ValueError:
        pass
    raise UnsafeDestinationError("Unexpected Instagram share destination")


def validate_media_destination(url: str) -> None:
    try:
        host = _safe_hostname(url)
        if urlsplit(url).scheme == "https" and host.endswith((".cdninstagram.com", ".fbcdn.net")):
            return
    except ValueError:
        pass
    raise UnsafeDestinationError("Unexpected Instagram media destination")
