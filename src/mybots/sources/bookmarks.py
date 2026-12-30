"""Public links only. These adapters never request a player, stream, cookie or audio."""

from __future__ import annotations

import hashlib
import re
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
        description = f"{self.title} · {title}\n{url}\nОткройте оригинал в сервисе."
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
