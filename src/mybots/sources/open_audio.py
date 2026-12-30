"""Track identity from public JSON-LD. Only CC0 recordings from the open catalogues."""

from __future__ import annotations

import asyncio
import json
import re
import unicodedata
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote, urlencode, urlsplit

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.media.probe import MediaProbe, MediaProbeError, normalize_ffprobe
from mybots.sources.bookmarks import BookmarkAdapter, TrackLink, track_link
from mybots.sources.fetch import FetchSpec
from mybots.sources.models import DownloadContext, MediaVariant, ResolvedContent, ResolvedItem
from mybots.storage.http import (
    SafeHttpClient,
    SafeHttpError,
    StreamResponse,
    UnsafeDestinationError,
)
from mybots.storage.service import StorageService

_CC0 = "https://creativecommons.org/publicdomain/zero/1.0/"
_ARCHIVE = "archive.org"
_OPENVERSE = "api.openverse.org"
_YANDEX = "music.yandex.ru"
_AUDIO_HOST = "cdn.freesound.org"
_JSON_LD = re.compile(
    r"""<script\b[^>]*type=["']application/ld\+json["'][^>]*>(.*?)</script>""", re.I | re.S
)


def _validate(url: str, host: str) -> None:
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.port not in (None, 443)
        or parts.username is not None
        or not (
            parts.hostname == host
            or (host == _ARCHIVE and (parts.hostname or "").endswith(".archive.org"))
        )
    ):
        raise UnsafeDestinationError("Unrecognized catalogue destination")


async def _read(client: SafeHttpClient, url: str, host: str) -> bytes:
    async with client.fetch_stream(
        url, max_bytes=2 * 1024 * 1024, validate_destination=lambda dest: _validate(dest, host)
    ) as response:
        if response.content_type not in {"text/html", "application/json", "text/plain"}:
            raise ValueError("Unexpected metadata type")
        return b"".join([chunk async for chunk in response.chunks])


def _object(data: object) -> dict[str, Any]:
    return cast(dict[str, Any], data) if isinstance(data, dict) else {}


def _records(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [_object(obj) for obj in cast(list[object], value)[:40]]


def _clean(value: object) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _name(value: object) -> str:
    return unicodedata.normalize("NFKC", _clean(value)).casefold()


@dataclass(frozen=True, slots=True)
class Recording:
    artist: str
    title: str
    ms: int

    def matches(self, artist: object, title: object) -> bool:
        return _name(artist) == _name(self.artist) and _name(title) == _name(self.title)

    def duration_ok(self, ms: int) -> bool:
        return abs(ms - self.ms) <= min(3000, max(250, self.ms // 40))


def read_card(page: bytes, track: TrackLink) -> Recording:
    for raw in _JSON_LD.findall(page.decode("utf-8", "replace")):
        try:
            row = _object(json.loads(raw))
        except ValueError:
            continue
        if row.get("@type") != "MusicRecording":
            continue
        ref = track_link(_clean(row.get("url")))
        if not ref or ref.key != track.key:
            continue
        title = _clean(row.get("name"))
        by = row.get("byArtist")
        artist = (
            ", ".join(_clean(p.get("name")) for p in _records(cast(list[object], by)))
            if isinstance(by, list)
            else _clean(_object(by).get("name"))
        )
        duration = re.fullmatch(
            r"PT(?:(\d{1,2})H)?(?:(\d{1,3})M)?(?:(\d{1,2}(?:\.\d+)?)S)?",
            _clean(row.get("duration")),
        )
        if duration and 0 < len(artist) <= 160 and 0 < len(title) <= 200:
            h, m, s = duration.groups("0")
            ms = round((int(h) * 3600 + int(m) * 60 + float(s)) * 1000)
            if ms > 0:
                return Recording(artist, title, ms)
    raise ValueError("No matching recording on the page")


class YandexMusicAdapter(BookmarkAdapter):
    concurrency_key = "yandex_music:metadata"

    def __init__(self, client: SafeHttpClient, limit: int):
        super().__init__("yandex_music")
        self.client = client
        self.limit = limit

    async def resolve(self, context: DownloadContext) -> ResolvedContent:
        track = track_link(context.normalized_url)
        if not track or track.service != self.key or context.action == "metadata_only":
            return await super().resolve(context)
        if context.action not in {"all", "auto", "audio"}:
            raise PermanentJobError("Audio track", "music_audio_only")
        url = f"https://{_YANDEX}{urlsplit(track.url).path}"
        try:
            async with asyncio.timeout(14):
                recording = read_card(await _read(self.client, url, _YANDEX), track)
        except (TimeoutError, SafeHttpError, ValueError, RecursionError) as exc:
            raise PermanentJobError(
                "Track metadata unavailable", "music_metadata_unavailable"
            ) from exc
        # The queued intent contains no file URLs or access credentials.
        spec = FetchSpec(
            "open_audio",
            track.key,
            "recording.mp3",
            source_key=self.key,
            max_bytes=self.limit,
            metadata={
                "artist": recording.artist,
                "title": recording.title,
                "duration_ms": recording.ms,
            },
        )
        identifier = "cc0:" + track.key
        item = ResolvedItem(
            1,
            identifier,
            "audio",
            title=recording.title,
            duration_ms=recording.ms,
            variants=[MediaVariant(kind="audio", mime="audio/mpeg", fetch_spec=spec)],
            metadata={"content_kind": "open_audio", "license": "CC0", "url": track.url},
        )
        return ResolvedContent(
            self.key,
            track.url,
            identifier,
            "single",
            title=recording.title,
            author=recording.artist,
            description="Аудио · CC0",
            items=[item],
            max_total_bytes=self.limit,
        )


class OpenAudioBackend:
    key = "open_audio"

    def __init__(self, client: SafeHttpClient, storage: StorageService, probe: MediaProbe):
        self.client = client
        self.storage = storage
        self.probe = probe

    async def _json(self, url: str, host: str) -> dict[str, Any]:
        return _object(json.loads(await _read(self.client, url, host)))

    async def _openverse(self, r: Recording) -> AsyncIterator[tuple[str, str]]:
        params = urlencode(
            {"q": f"{r.artist} {r.title}", "license": "cc0", "source": "freesound", "page_size": 10}
        )
        result = await self._json(f"https://{_OPENVERSE}/v1/audio/?{params}", _OPENVERSE)
        for row in _records(result.get("results")):
            url = _clean(row.get("url"))
            duration = row.get("duration")
            if (
                row.get("source") == "freesound"
                and row.get("license") == "cc0"
                and row.get("license_url") == _CC0
                and row.get("filetype") == "mp3"
                and isinstance(duration, int)
                and r.duration_ok(duration)
                and r.matches(row.get("creator"), row.get("title"))
                and url.startswith(f"https://{_AUDIO_HOST}/")
                and url.endswith(".mp3")
            ):
                yield url, _AUDIO_HOST

    async def _archive(self, r: Recording) -> AsyncIterator[tuple[str, str]]:
        title = re.sub(r"[^\w ]", " ", r.title)
        artist = re.sub(r"[^\w ]", " ", r.artist)
        query = (
            f'mediatype:audio AND licenseurl:"{_CC0}" AND title:"{title}" AND creator:"{artist}"'
        )
        params = urlencode({"q": query, "fl[]": "identifier", "rows": 3, "output": "json"})
        hits = await self._json(f"https://{_ARCHIVE}/advancedsearch.php?{params}", _ARCHIVE)
        for hit in _records(_object(hits.get("response")).get("docs"))[:3]:
            identifier = _clean(hit.get("identifier"))
            if not re.fullmatch(r"[\w-][\w.-]{0,99}", identifier, re.ASCII):
                continue
            obj = await self._json(f"https://{_ARCHIVE}/metadata/{identifier}", _ARCHIVE)
            meta = _object(obj.get("metadata"))
            if (
                meta.get("identifier") != identifier
                or meta.get("mediatype") != "audio"
                or meta.get("licenseurl") != _CC0
                or meta.get("access-restricted-item")
                or obj.get("is_dark")
                or not r.matches(meta.get("creator"), meta.get("title"))
            ):
                continue
            for file in _records(obj.get("files")):
                name = _clean(file.get("name"))
                if (
                    file.get("private")
                    or file.get("source") != "original"
                    or not name.lower().endswith(".mp3")
                    or "/" in name
                    or "\\" in name
                    or file.get("licenseurl", _CC0) != _CC0
                    or not r.matches(file.get("artist", r.artist), file.get("title"))
                ):
                    continue
                yield f"https://{_ARCHIVE}/download/{identifier}/{quote(name, safe='')}", _ARCHIVE

    async def _download(self, url: str, host: str, limit: int, r: Recording) -> Path:
        async with self.client.fetch_stream(
            url, max_bytes=limit, validate_destination=lambda dest: _validate(dest, host)
        ) as response:
            if response.content_type not in {"audio/mpeg", "audio/mp3", "application/octet-stream"}:
                raise ValueError("Not an audio file")
            tmp = self.storage.temporary_path(".mp3")
            try:
                with tmp.open("wb") as out:
                    async for block in response.chunks:
                        await asyncio.to_thread(out.write, block)
                info = normalize_ffprobe(await self.probe.probe(tmp, local_media=True))
                if (
                    info.container != "mp3"
                    or info.audio_codec != "mp3"
                    or not info.duration_ms
                    or not r.duration_ok(info.duration_ms)
                ):
                    raise ValueError("Incomplete or wrong recording")
                tags = _object(_object((info.raw_probe or {}).get("format")).get("tags"))
                if not r.matches(tags.get("artist", r.artist), tags.get("title", r.title)):
                    raise ValueError("Conflicting tags")
                return tmp
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise

    async def _select(self, r: Recording, limit: int) -> Path:
        unavailable = False
        for provider in (self._openverse, self._archive):
            try:
                async with asyncio.timeout(35):
                    async for url, host in provider(r):
                        try:
                            return await self._download(url, host, limit, r)
                        except (MediaProbeError, ValueError, OverflowError):
                            continue
                        except SafeHttpError:
                            unavailable = True
            except (SafeHttpError, TimeoutError, ValueError, RecursionError):
                unavailable = True
        if unavailable:
            raise RetryableJobError(
                "Catalogue temporarily unavailable", "music_catalog_unavailable"
            )
        raise PermanentJobError("No verified CC0 recording", "music_not_found")

    @asynccontextmanager
    async def stream(self, spec: FetchSpec) -> AsyncGenerator[StreamResponse, None]:
        r = Recording(
            str(spec.metadata["artist"]),
            str(spec.metadata["title"]),
            int(str(spec.metadata["duration_ms"])),
        )
        tmp = await self._select(r, spec.max_bytes or self.client.max_bytes)
        try:

            async def chunks() -> AsyncIterator[bytes]:
                with tmp.open("rb") as stream:
                    while block := await asyncio.to_thread(stream.read, 65536):
                        yield block

            yield StreamResponse(spec.locator, 200, "audio/mpeg", tmp.stat().st_size, chunks())
        finally:
            tmp.unlink(missing_ok=True)
