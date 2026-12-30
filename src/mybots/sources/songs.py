"""Track metadata only. Never request previews or URLs returned as audio streams."""

from __future__ import annotations

import asyncio
import html
import json
import re
import time
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import quote, urlencode, urlsplit

from mybots.core.presentation import source_caption
from mybots.storage.http import SafeHttpClient, SafeHttpError, UnsafeDestinationError

_ALBUM = re.compile(r"(?i)(?:^|\s)(?:альбом(?:а)?|album|из альбома)\b.*$")
_LABELS = {
    "исполнитель",
    "артист",
    "название",
    "песня",
    "трек",
    "слушать",
    "скачать",
    "artist",
    "track",
    "title",
    "song",
    "official",
    "audio",
    "lyrics",
    "feat",
    "ft",
}
_ALIASES = {"mister": "mr", "мистер": "mr"}


def song_query(raw: str) -> str:
    raw = unicodedata.normalize("NFKC", raw).casefold().replace("ё", "е")
    lines = " ".join(_ALBUM.sub("", line) for line in raw.splitlines())
    words = [match[0] for match in re.finditer(r"[^\W_]+", lines)]
    return " ".join(dict.fromkeys(_ALIASES.get(w, w) for w in words if w not in _LABELS))


@dataclass(frozen=True, slots=True)
class Track:
    title: str
    artist: str
    site: str
    url: str

    def rank(self, wanted: set[str]) -> int:
        title = set(song_query(self.title).split())
        words = title | set(song_query(self.artist).split())
        if not wanted or not wanted <= words or not title.intersection(wanted):
            return -1
        return (100 if wanted == words else 50 if title == wanted else 0) - len(words - wanted)

    @property
    def caption(self) -> str:
        return (
            f"<b>{html.escape(self.artist[:90])} — {html.escape(self.title[:100])}</b>\n"
            + source_caption(self.url, self.site)
        )


def _obj(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _tracks(raw: bytes, apple: bool) -> list[Track]:
    rows = _obj(json.loads(raw)).get("results" if apple else "data")
    found: list[Track] = []
    if not isinstance(rows, list):
        return found
    for record in cast(list[object], rows)[:10]:
        row = _obj(record)
        if apple:
            title, artist = row.get("trackName"), row.get("artistName")
            track_id = str(row.get("trackId", ""))
            album_id = str(row.get("collectionId", ""))
            if not re.fullmatch(r"\d{1,20}", album_id):
                continue
            url = f"https://music.apple.com/us/album/{album_id}?i={track_id}"
        else:
            title, artist = row.get("title"), _obj(row.get("artist")).get("name")
            track_id = str(row.get("id", ""))
            url = f"https://www.deezer.com/track/{track_id}"
        if (
            isinstance(title, str)
            and title.strip()
            and isinstance(artist, str)
            and artist.strip()
            and re.fullmatch(r"[0-9]{1,20}", track_id)
        ):
            found.append(
                Track(title.strip(), artist.strip(), "Apple Music" if apple else "Deezer", url)
            )
    return found


class SongCatalog:
    def __init__(self, http: SafeHttpClient) -> None:
        self.http = http
        self.cache: OrderedDict[str, tuple[float, list[Track]]] = OrderedDict()
        self._lock = asyncio.Lock()
        self._next = 0.0

    async def _lookup(self, query: str, apple: bool) -> list[Track]:
        host = "itunes.apple.com" if apple else "api.deezer.com"
        path = (
            "search?"
            + urlencode(
                {"term": query, "country": "us", "media": "music", "entity": "song", "limit": 10}
            )
            if apple
            else "search/track?" + urlencode({"q": query, "limit": 10})
        )

        def allowed(url: str) -> None:
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.netloc != host:
                raise UnsafeDestinationError("Unexpected catalog destination")

        try:
            async with (
                asyncio.timeout(6),
                self.http.fetch_stream(
                    f"https://{host}/{path}", max_bytes=256 * 1024, validate_destination=allowed
                ) as response,
            ):
                return _tracks(b"".join([p async for p in response.chunks]), apple)
        except (SafeHttpError, TimeoutError, ValueError, OSError):
            return []

    async def search(self, query: str) -> list[Track]:
        key = " ".join(sorted(query.split()))
        async with self._lock:
            cached = self.cache.get(key)
            if cached and cached[0] > time.monotonic():
                return cached[1]
            if self._next > time.monotonic():
                await asyncio.sleep(self._next - time.monotonic())
            self._next = time.monotonic() + 3.1
            catalogs = await asyncio.gather(self._lookup(query, True), self._lookup(query, False))
            wanted = set(query.split())
            ranked = sorted(
                (t for entries in catalogs for t in entries if t.rank(wanted) >= 0),
                key=lambda t: t.rank(wanted),
                reverse=True,
            )
            unique: dict[tuple[str, str, str], Track] = {}
            for track in ranked:
                unique.setdefault(
                    (song_query(track.title), song_query(track.artist), track.site), track
                )
            results = list(unique.values())[:4]
            self.cache[key] = (time.monotonic() + (600 if results else 30), results)
            if len(self.cache) > 128:
                self.cache.popitem(last=False)
            return results


def song_answer(query: str, results: list[Track]) -> str:
    if results:
        return "\n\n".join(t.caption for t in results)
    return (
        "Точного совпадения нет или каталоги недоступны. Уточните исполнителя и название.\n"
        + source_caption(
            "https://music.apple.com/us/search?term=" + quote(query), "Поиск в Apple Music"
        )
        + "\n"
        + source_caption("https://www.deezer.com/search/" + quote(query), "Поиск в Deezer")
    )
