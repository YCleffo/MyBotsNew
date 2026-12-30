"""Canonical music links and the bookmark fallback for non-downloadable items."""

from __future__ import annotations

import hashlib
import html
import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from mybots.core.errors import SourceNotSupportedError
from mybots.core.types import JSONObject
from mybots.sources.models import DownloadContext, NormalizedSource, ResolvedContent, ResolvedItem

SERVICES = {
    "spotify": ("Spotify", ("open.spotify.com", "spotify.link", "spotify.app.link")),
    "soundcloud": (
        "SoundCloud",
        ("soundcloud.com", "www.soundcloud.com", "m.soundcloud.com", "on.soundcloud.com"),
    ),
    "yandex_music": (
        "Яндекс Музыка",
        (
            "music.yandex.ru",
            "music.yandex.com",
            "music.yandex.by",
            "music.yandex.kz",
            "music.yandex.uz",
        ),
    ),
}
_LABELS = {
    "track": "Трек",
    "album": "Альбом",
    "artist": "Исполнитель",
    "playlist": "Плейлист",
    "playlists": "Плейлист",
    "episode": "Выпуск",
    "show": "Подкаст",
    "sets": "Подборка",
}


@dataclass(frozen=True, slots=True)
class TrackLink:
    service: str
    url: str
    key: str

    def caption(self) -> str:
        return f'Источник: <a href="{html.escape(self.url)}">{SERVICES[self.service][0]}</a>'


def track_link(url: str) -> TrackLink | None:
    """Match only explicit track links, without fetching or resolving redirects."""
    try:
        parts = urlsplit(url)
        if (
            parts.scheme not in {"https", "http"}
            or parts.port not in (None, 80, 443)
            or parts.username
            or parts.password
        ):
            return None
    except ValueError:
        return None
    path = parts.path.rstrip("/")
    for key, (_, hosts) in SERVICES.items():
        if parts.hostname not in hosts:
            continue
        canonical = f"https://{parts.hostname}{path}"
        if key == "yandex_music":
            match = re.fullmatch(r"/(?:album/[0-9]+/)?track/([0-9]{1,24})", path)
            if match:
                return TrackLink(key, canonical, "yandex_music:" + match[1])
        if key == "spotify" and (
            match := re.fullmatch(r"/(?:intl-[a-z]+/)?track/([A-Za-z0-9]{1,64})", path)
        ):
            return TrackLink(key, canonical, "spotify:" + match[1])
        if (
            key == "soundcloud"
            and parts.hostname in hosts[:3]
            and re.fullmatch(r"/[A-Za-z0-9_-]{1,120}/[A-Za-z0-9_-]{1,180}", path)
        ):
            return TrackLink(key, canonical, "soundcloud:" + path)
    return None


def bookmark_notice(url: str, title: str) -> str:
    track = track_link(url)
    if track:
        return (
            f"Источник: {SERVICES[track.service][0]}\n"
            "В вашей медиатеке нет файла для этого трека. Пришлите аудиофайл "
            "в личный чат бота со ссылкой в подписи. В следующий раз по этой ссылке придёт аудио."
        )
    return f"{title}\nПо этой ссылке доступен только переход в музыкальный сервис."


class BookmarkAdapter:
    def __init__(self, key: str) -> None:
        self.key = key
        self.title, self.hosts = SERVICES[key]

    def match(self, url: str) -> bool:
        try:
            return urlsplit(url).hostname in self.hosts
        except ValueError:
            return False

    async def normalize(self, url: str) -> NormalizedSource:
        parts = urlsplit(url)
        path = parts.path.rstrip("/")
        if (
            not self.match(url)
            or parts.scheme not in ("http", "https")
            or parts.username
            or parts.password
            or parts.port not in (None, 80, 443)
            or not path
            or len(path) > 700
            or "\\" in path
            or any(piece in (".", "..") for piece in unquote(path).split("/"))
        ):
            raise SourceNotSupportedError()
        canonical = f"https://{parts.hostname}{path}"
        identifier = hashlib.sha256(canonical.encode()).hexdigest()[:40]
        return NormalizedSource(canonical, canonical, identifier, self.key)

    async def resolve(self, context: DownloadContext) -> ResolvedContent:
        norm = await self.normalize(context.normalized_url)
        url = norm.normalized_url
        parts = unquote(urlsplit(url).path).strip("/").split("/")
        kind = next((_LABELS[p] for p in reversed(parts[:-1]) if p in _LABELS), "Ссылка")
        slug = parts[-1] if self.key != "soundcloud" else " / ".join(parts[-2:])
        label = re.sub(r"[^\w .\-/]", "", slug)[:90].replace("-", " ").strip()
        title = f"{kind} · {label or self.title}"
        description = bookmark_notice(url, f"{self.title} · {title}")
        metadata: JSONObject = {"url": url, "text_only": True, "content_kind": "bookmark"}
        return ResolvedContent(
            self.key,
            url,
            norm.external_id,
            "single",
            title=title,
            description=description,
            metadata=metadata,
            items=[ResolvedItem(1, norm.external_id, "unknown", title=title, metadata=metadata)],
        )
