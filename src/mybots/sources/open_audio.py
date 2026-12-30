"""Yandex Music acquisition: API metadata plus OAuth/cookie audio download."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import tempfile
import time
import xml.etree.ElementTree as ET  # nosec B405
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote, urlencode, urlsplit

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.media.ffmpeg import FfmpegError, FfmpegRunner
from mybots.media.probe import MediaProbe, MediaProbeError, normalize_ffprobe
from mybots.sources.access.models import (
    FailureScope,
    SourceAccessFailure,
    SourceAccessFailureKind,
    SourceAuthPolicy,
)
from mybots.sources.bookmarks import SERVICES, BookmarkAdapter
from mybots.sources.fetch import FetchSpec
from mybots.sources.models import (
    DownloadContext,
    MediaVariant,
    NormalizedSource,
    ResolvedContent,
    ResolvedItem,
)
from mybots.storage.http import (
    SafeHttpClient,
    SafeHttpError,
    StreamResponse,
    UnsafeDestinationError,
)
from mybots.storage.service import StorageService

if TYPE_CHECKING:
    from mybots.sources.access.service import SourceAccessService
    from mybots.sources.backends.yt_dlp import YtDlpRunner

API_HOST = "api.music.yandex.ru"
API_BASE = f"https://{API_HOST}"
WEB_CLIENT = "YandexMusicWebNext"
DESKTOP_CLIENT = "YandexMusicDesktopAppWindows/1"
FILE_INFO_SECRET = "kzqU4XhfCaY6B6JTHODeq5"
DOWNLOAD_KEY_SALT = "XGRlBW9FXlekgbPrRHuSiA"
META_HEADERS = {
    "x-yandex-music-client": WEB_CLIENT,
    "accept-language": "ru",
    "referer": "https://music.yandex.ru/",
    "user-agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/142.0.0.0 YaBrowser/25.12.0.0 Safari/537.36"
    ),
}


@dataclass(frozen=True, slots=True)
class YandexLink:
    kind: str
    canonical_url: str
    track_id: str | None = None
    album_id: str | None = None
    user: str | None = None
    kind_id: str | None = None


@dataclass(frozen=True, slots=True)
class TrackInfo:
    track_id: str
    album_id: str
    title: str
    artist: str
    duration_ms: int
    cover_url: str
    available: bool


def _clean(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("expected JSON object")
    return cast(dict[str, Any], value)


def _list(value: object) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else []


def _parse_link(url: str) -> YandexLink | None:
    hosts = SERVICES["yandex_music"][1]
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if (
        parts.hostname not in hosts
        or parts.scheme not in ("http", "https")
        or parts.username
        or parts.password
        or parts.port not in (None, 80, 443)
    ):
        return None
    path = parts.path.rstrip("/")
    host = parts.hostname or ""
    pieces = path.split("/")
    if (
        len(pieces) == 5
        and pieces[1] == "album"
        and pieces[2].isdigit()
        and pieces[3] == "track"
        and pieces[4].isdigit()
    ):
        return YandexLink(
            "track",
            f"https://{host}/album/{pieces[2]}/track/{pieces[4]}",
            track_id=pieces[4],
            album_id=pieces[2],
        )
    if len(pieces) == 3 and pieces[1] == "track" and pieces[2].isdigit():
        return YandexLink("track", f"https://{host}/track/{pieces[2]}", track_id=pieces[2])
    if len(pieces) == 3 and pieces[1] == "album" and pieces[2].isdigit():
        return YandexLink("album", f"https://{host}/album/{pieces[2]}", album_id=pieces[2])
    if (
        len(pieces) == 5
        and pieces[1] == "users"
        and pieces[3] == "playlists"
        and pieces[4].isdigit()
        and all(ch.isalnum() or ch in "._-" for ch in pieces[2])
    ):
        return YandexLink(
            "playlist",
            f"https://{host}/users/{pieces[2]}/playlists/{pieces[4]}",
            user=pieces[2],
            kind_id=pieces[4],
        )
    return None


def _validate_api_destination(url: str) -> None:
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.username
        or parts.password
        or parts.port not in (None, 443)
        or parts.hostname not in {API_HOST, "api.music.yandex.net"}
    ):
        raise UnsafeDestinationError("unexpected Yandex Music API destination")


def _validate_media_destination(url: str) -> None:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (
        parts.scheme != "https"
        or parts.username
        or parts.password
        or parts.port not in (None, 443)
        or not (host == API_HOST or host.endswith(".yandex.net"))
    ):
        raise UnsafeDestinationError("unexpected Yandex Music media destination")


async def _get_bytes(
    client: SafeHttpClient,
    url: str,
    *,
    headers: dict[str, str],
    max_bytes: int,
) -> bytes:
    async with client.fetch_stream(
        url,
        max_bytes=max_bytes,
        validate_destination=_validate_api_destination,
        headers=headers,
    ) as response:
        chunks = [chunk async for chunk in response.chunks]
        return b"".join(chunks)


async def _get_json(
    client: SafeHttpClient,
    url: str,
    *,
    headers: dict[str, str],
    max_bytes: int = 2 * 1024 * 1024,
) -> dict[str, Any]:
    body = await _get_bytes(client, url, headers=headers, max_bytes=max_bytes)
    return _object(json.loads(body))


async def _get_text(
    client: SafeHttpClient,
    url: str,
    *,
    headers: dict[str, str],
    max_bytes: int = 128 * 1024,
) -> str:
    body = await _get_bytes(client, url, headers=headers, max_bytes=max_bytes)
    return body.decode("utf-8", errors="replace")


def _artists_text(artists: object) -> str:
    names: list[str] = []
    for entry in _list(artists):
        if isinstance(entry, dict):
            name = _clean(cast(dict[str, Any], entry).get("name"))
            if name:
                names.append(name)
    return ", ".join(names)


def _cover_url(value: object) -> str:
    uri = _clean(value)
    if not uri:
        return ""
    uri = uri.replace("%%", "400x400")
    if uri.startswith("//"):
        return "https:" + uri
    if not uri.startswith("http"):
        return "https://" + uri
    return uri


def _track_info(row: dict[str, Any]) -> TrackInfo | None:
    track_id = _clean(row.get("id"))
    title = _clean(row.get("title"))
    if not track_id.isdigit() or not title:
        return None
    duration = row.get("durationMs")
    duration_ms = duration if isinstance(duration, int) and duration > 0 else 0
    album_id = ""
    albums = _list(row.get("albums"))
    if albums and isinstance(albums[0], dict):
        album_id = _clean(cast(dict[str, Any], albums[0]).get("id"))
    return TrackInfo(
        track_id=track_id,
        album_id=album_id if album_id.isdigit() else "",
        title=title,
        artist=_artists_text(row.get("artists")),
        duration_ms=duration_ms,
        cover_url=_cover_url(row.get("coverUri")),
        available=bool(row.get("available", True)),
    )


def _download_key(path: str, signature: str) -> str:
    payload = (DOWNLOAD_KEY_SALT + path[1:] + signature).encode()
    return hashlib.md5(payload, usedforsecurity=False).hexdigest()


def _extract_file_info_url(payload: dict[str, Any]) -> str | None:
    candidates: list[object] = []
    result = payload.get("result")
    if isinstance(result, dict):
        result_obj = cast(dict[str, Any], result)
        candidates.extend(
            [
                result_obj.get("urls"),
                result_obj.get("url"),
                result_obj.get("downloadUrl"),
                result_obj.get("src"),
            ]
        )
        download_info = result_obj.get("downloadInfo")
        if isinstance(download_info, dict):
            candidates.append(cast(dict[str, Any], download_info).get("url"))
    candidates.extend([payload.get("urls"), payload.get("url")])
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.startswith("https://"):
            return candidate
        if isinstance(candidate, list):
            for entry in cast(list[object], candidate):
                if isinstance(entry, str) and entry.startswith("https://"):
                    return entry
    return None


def _file_info_url(track_id: str, *, quality: str, codecs: str, transports: str) -> str:
    timestamp = str(int(time.time()))
    payload = f"{timestamp}{track_id}{quality}{codecs}{transports}"
    digest = hmac.new(FILE_INFO_SECRET.encode(), payload.encode(), hashlib.sha256).digest()
    sign = base64.b64encode(digest).decode().rstrip("=")
    query = urlencode(
        {
            "ts": timestamp,
            "trackId": track_id,
            "quality": quality,
            "codecs": codecs,
            "transports": transports,
            "sign": sign,
        }
    )
    return f"{API_BASE}/resources/v2/file-info?{query}"


def _cookie_header(path: Path | None) -> str:
    if path is None or not path.is_file():
        return ""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    hosts = ("yandex.ru", "music.yandex.ru", "api.music.yandex.ru", "yandex.net")
    pairs: list[str] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_") :]
        elif line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) < 7:
            continue
        domain = fields[0].lstrip(".").lower()
        if not any(domain == host or domain.endswith("." + host) for host in hosts):
            continue
        if fields[5] and fields[6]:
            pairs.append(f"{fields[5]}={fields[6]}")
    if pairs:
        return "; ".join(pairs)
    stripped = raw.strip()
    if "=" in stripped and "\n" not in stripped and len(stripped) < 8192:
        return stripped
    return ""


def _normalize_oauth_token(value: str) -> str:
    token = value.strip()
    if token.lower().startswith("oauth "):
        token = token[6:].strip()
    return token


class YandexMusicAdapter(BookmarkAdapter):
    def __init__(self, client: SafeHttpClient, limit: int) -> None:
        super().__init__("yandex_music")
        self.client = client
        self.limit = limit

    async def normalize(self, url: str) -> NormalizedSource:
        norm = await super().normalize(url)
        link = _parse_link(norm.normalized_url)
        if link is not None:
            external_id = hashlib.sha256(link.canonical_url.encode()).hexdigest()[:40]
            return NormalizedSource(link.canonical_url, link.canonical_url, external_id, self.key)
        return norm

    async def resolve(self, context: DownloadContext) -> ResolvedContent:
        if context.action not in {"auto", "audio", "document", "all"}:
            raise PermanentJobError(
                "По ссылке на Яндекс Музыку доступно только аудио.", "music_audio_only"
            )
        link = _parse_link(context.normalized_url)
        if link is None:
            return await super().resolve(context)
        try:
            if link.kind == "track":
                return await self._resolve_track(link)
            if link.kind == "album":
                return await self._resolve_album(link)
            return await self._resolve_playlist(link)
        except PermanentJobError:
            raise
        except (SafeHttpError, ValueError, KeyError, TypeError, TimeoutError, OSError) as exc:
            raise PermanentJobError(
                "Не удалось прочитать карточку Яндекс Музыки. Проверьте ссылку.",
                "music_metadata_unavailable",
            ) from exc

    async def _resolve_track(self, link: YandexLink) -> ResolvedContent:
        assert link.track_id is not None
        reference = f"{link.track_id}:{link.album_id}" if link.album_id else link.track_id
        try:
            payload = await _get_json(
                self.client,
                f"{API_BASE}/tracks/{reference}",
                headers=META_HEADERS,
            )
        except SafeHttpError:
            if not link.album_id:
                raise
            payload = await _get_json(
                self.client,
                f"{API_BASE}/tracks/{link.track_id}",
                headers=META_HEADERS,
            )
        rows = _list(payload.get("result"))
        if not rows and link.album_id:
            payload = await _get_json(
                self.client,
                f"{API_BASE}/tracks/{link.track_id}",
                headers=META_HEADERS,
            )
            rows = _list(payload.get("result"))
        row = next(
            (
                cast(dict[str, Any], entry)
                for entry in rows
                if isinstance(entry, dict)
                and _clean(cast(dict[str, Any], entry).get("id")) == link.track_id
            ),
            cast(dict[str, Any], rows[0]) if rows and isinstance(rows[0], dict) else None,
        )
        info = _track_info(row) if row is not None else None
        if info is None or not info.available:
            raise PermanentJobError("Трек недоступен в Яндекс Музыке.", "music_not_found")
        item = self._item(info, 1)
        return ResolvedContent(
            self.key,
            link.canonical_url,
            f"yandex_music:track:{info.track_id}",
            "single",
            title=info.title,
            description="Трек · Яндекс Музыка",
            author=info.artist or None,
            metadata={"url": link.canonical_url, "content_kind": "yandex_music"},
            items=[item],
            max_total_bytes=self.limit,
        )

    async def _resolve_album(self, link: YandexLink) -> ResolvedContent:
        assert link.album_id is not None
        payload = await _get_json(
            self.client,
            f"{API_BASE}/albums/{link.album_id}/with-tracks",
            headers=META_HEADERS,
        )
        result = payload.get("result")
        if not isinstance(result, dict):
            raise PermanentJobError("Альбом недоступен в Яндекс Музыке.", "music_not_found")
        album = cast(dict[str, Any], result)
        tracks: list[TrackInfo] = []
        for volume in _list(album.get("volumes")):
            for row in _list(volume):
                if isinstance(row, dict):
                    info = _track_info(cast(dict[str, Any], row))
                    if info is not None and info.available:
                        tracks.append(info)
        if not tracks:
            raise PermanentJobError("В альбоме нет доступных треков.", "music_not_found")
        title = _clean(album.get("title")) or f"Альбом {link.album_id}"
        return self._collection(link, title, _artists_text(album.get("artists")), tracks, "Альбом")

    async def _resolve_playlist(self, link: YandexLink) -> ResolvedContent:
        assert link.user is not None and link.kind_id is not None
        payload = await _get_json(
            self.client,
            f"{API_BASE}/users/{quote(link.user, safe='')}/playlists/{link.kind_id}",
            headers=META_HEADERS,
        )
        result = payload.get("result")
        if not isinstance(result, dict):
            raise PermanentJobError("Плейлист недоступен в Яндекс Музыке.", "music_not_found")
        playlist = cast(dict[str, Any], result)
        tracks: list[TrackInfo] = []
        missing: list[str] = []
        for entry in _list(playlist.get("tracks")):
            if not isinstance(entry, dict):
                continue
            entry_obj = cast(dict[str, Any], entry)
            row = entry_obj.get("track")
            if isinstance(row, dict):
                info = _track_info(cast(dict[str, Any], row))
                if info is not None and info.available:
                    tracks.append(info)
            else:
                identifier = _clean(entry_obj.get("id"))
                if identifier.isdigit():
                    missing.append(identifier)
        if missing:
            ids = quote(",".join(missing), safe=",")
            extra = await _get_json(
                self.client,
                f"{API_BASE}/tracks?trackIds={ids}",
                headers=META_HEADERS,
            )
            by_id: dict[str, TrackInfo] = {}
            for row in _list(extra.get("result")):
                if isinstance(row, dict):
                    info = _track_info(cast(dict[str, Any], row))
                    if info is not None:
                        by_id[info.track_id] = info
            for identifier in missing:
                info = by_id.get(identifier)
                if info is not None and info.available:
                    tracks.append(info)
        if not tracks:
            raise PermanentJobError("В плейлисте нет доступных треков.", "music_not_found")
        author_info = playlist.get("owner")
        author = ""
        if isinstance(author_info, dict):
            owner = cast(dict[str, Any], author_info)
            author = _clean(owner.get("name")) or _clean(owner.get("login"))
        title = _clean(playlist.get("title")) or f"Плейлист {link.kind_id}"
        return self._collection(link, title, author, tracks, "Плейлист")

    def _collection(
        self,
        link: YandexLink,
        title: str,
        author: str,
        tracks: list[TrackInfo],
        label: str,
    ) -> ResolvedContent:
        items = [self._item(info, position) for position, info in enumerate(tracks, 1)]
        identifier = (
            f"yandex_music:album:{link.album_id}"
            if link.kind == "album"
            else f"yandex_music:playlist:{link.user}:{link.kind_id}"
        )
        return ResolvedContent(
            self.key,
            link.canonical_url,
            identifier,
            "collection",
            title=title,
            description=f"{label} · {len(items)} треков · Яндекс Музыка",
            author=author or None,
            metadata={"url": link.canonical_url, "content_kind": "yandex_music"},
            items=items,
            collection_kind="playlist",
            max_total_bytes=None,
        )

    def _item(self, info: TrackInfo, position: int) -> ResolvedItem:
        track_url = (
            f"https://music.yandex.ru/album/{info.album_id}/track/{info.track_id}"
            if info.album_id
            else f"https://music.yandex.ru/track/{info.track_id}"
        )
        spec = FetchSpec(
            "open_audio",
            track_url,
            f"track-{info.track_id}.mp3",
            source_key=self.key,
            max_bytes=self.limit,
            metadata={
                "track_id": info.track_id,
                "album_id": info.album_id,
                "artist": info.artist,
                "title": info.title,
                "duration_ms": info.duration_ms,
            },
        )
        variant = MediaVariant(
            format_id=f"yandex_music_{info.track_id}",
            protocol="https",
            mime="audio/mpeg",
            container="mp3",
            codec="mp3",
            duration_ms=info.duration_ms or None,
            kind="audio",
            fetch_spec=spec,
        )
        return ResolvedItem(
            position,
            f"yandex_music:track:{info.track_id}",
            "audio",
            title=info.title,
            duration_ms=info.duration_ms or None,
            thumbnail=info.cover_url or None,
            variants=[variant],
            metadata={
                "url": track_url,
                "content_kind": "yandex_music",
                "artist": info.artist,
            },
        )


class _NoMatchError(Exception):
    pass


class OpenAudioBackend:
    key = "open_audio"

    def __init__(
        self,
        client: SafeHttpClient,
        storage: StorageService,
        probe: MediaProbe,
        *,
        oauth_token: str = "",
        quality: str = "lossless",
        cookies_file: Path | None = None,
        yt_dlp_runner: YtDlpRunner | None = None,
        ffmpeg: FfmpegRunner | None = None,
        source_access: SourceAccessService | None = None,
    ) -> None:
        self.client = client
        self.storage = storage
        self.probe = probe
        self.oauth_token = _normalize_oauth_token(oauth_token)
        self.quality = quality if quality in {"lossless", "hq"} else "lossless"
        self.cookies_file = cookies_file
        self.yt_dlp_runner = yt_dlp_runner
        self.ffmpeg = ffmpeg
        self.source_access = source_access

    @asynccontextmanager
    async def stream(self, spec: FetchSpec) -> AsyncGenerator[StreamResponse]:
        track_id = _clean(spec.metadata.get("track_id"))
        album_id = _clean(spec.metadata.get("album_id"))
        title = _clean(spec.metadata.get("title"))
        artist = _clean(spec.metadata.get("artist"))
        duration_raw = spec.metadata.get("duration_ms")
        duration_ms = duration_raw if isinstance(duration_raw, int) and duration_raw > 0 else 0
        max_bytes = spec.max_bytes or self.client.max_bytes
        if not track_id.isdigit():
            raise PermanentJobError("Некорректный идентификатор трека.", "yandex_fetch_invalid")
        temp_files: list[Path] = []
        target = self.storage.temporary_path(".mp3")
        temp_files.append(target)
        try:
            path = await self._acquire_audio(
                target, track_id, album_id, title, artist, duration_ms, max_bytes, temp_files
            )
            try:
                raw_probe = await self.probe.probe(path, local_media=True)
                inspection = normalize_ffprobe(raw_probe)
            except (MediaProbeError, ValueError) as exc:
                raise PermanentJobError("Файл повреждён.", "music_audio_invalid") from exc
            if inspection.audio_codec is None:
                raise PermanentJobError("В файле нет аудиодорожки.", "music_audio_invalid")
            if inspection.container != "mp3":
                path = await self._transcode_to_mp3(path, max_bytes, temp_files)
            async with self._yield_file(spec.locator, path) as response:
                yield response
        finally:
            for candidate in temp_files:
                await asyncio.to_thread(candidate.unlink, missing_ok=True)

    @asynccontextmanager
    async def _yield_file(self, locator: str, path: Path) -> AsyncGenerator[StreamResponse]:
        async def chunks() -> AsyncGenerator[bytes]:
            with path.open("rb") as file:
                while data := await asyncio.to_thread(file.read, 65536):
                    yield data

        size = await asyncio.to_thread(lambda: path.stat().st_size)
        yield StreamResponse(locator, 200, "audio/mpeg", size, chunks())

    async def _acquire_audio(
        self,
        target: Path,
        track_id: str,
        album_id: str,
        title: str,
        artist: str,
        duration_ms: int,
        max_bytes: int,
        temp_files: list[Path],
    ) -> Path:
        first_error: Exception | None = None
        preview_seen = False
        if self.oauth_token:
            try:
                url = await self._oauth_download_url(track_id, album_id)
                await self._download_to(url, target, max_bytes)
                return target
            except (PermanentJobError, SafeHttpError, ValueError, OSError) as exc:
                first_error = first_error or exc
        if self.cookies_file is not None and self.cookies_file.is_file():
            try:
                header = _cookie_header(self.cookies_file)
                url, preview = await self._download_info_url(track_id, album_id, header)
                if not preview:
                    await self._download_to(url, target, max_bytes)
                    return target
                preview_seen = True
            except (PermanentJobError, SafeHttpError, ValueError, OSError) as exc:
                first_error = first_error or exc
        if self.source_access is not None:
            try:
                path, _ = await self.source_access.execute_access(
                    "yandex_music",
                    SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL,
                    lambda cookies: self._cookie_attempt(
                        cookies, target, track_id, album_id, max_bytes
                    ),
                    persist_source_cooldown=False,
                )
                return path
            except SourceAccessFailure as exc:
                preview_seen = preview_seen or exc.kind in {
                    SourceAccessFailureKind.AUTH_REQUIRED,
                    SourceAccessFailureKind.AUTH_EXPIRED,
                    SourceAccessFailureKind.AUTH_INVALID,
                }
                first_error = first_error or exc
            except (PermanentJobError, SafeHttpError, ValueError, OSError) as exc:
                first_error = first_error or exc
        else:
            try:
                url, preview = await self._download_info_url(track_id, album_id, "")
                if not preview:
                    await self._download_to(url, target, max_bytes)
                    return target
                preview_seen = True
            except (PermanentJobError, SafeHttpError, ValueError, OSError) as exc:
                first_error = first_error or exc
        if title:
            found = await self._search_external(
                f"{artist} - {title}".strip(" -"),
                title,
                artist,
                duration_ms,
                target,
                max_bytes,
                temp_files,
            )
            if found is not None:
                return found
        if preview_seen:
            raise PermanentJobError(
                "Яндекс Музыка отдала только превью. Добавьте YANDEX_MUSIC_OAUTH_TOKEN "
                "или cookies Яндекс Музыки с подпиской.",
                "music_preview_only",
            )
        if isinstance(first_error, SafeHttpError):
            raise RetryableJobError(
                "Яндекс Музыка временно недоступна.", "music_catalog_unavailable"
            )
        raise PermanentJobError(
            "Не удалось получить полную запись трека из Яндекс Музыки.", "music_not_found"
        )

    async def _cookie_attempt(
        self,
        cookies: Path | None,
        target: Path,
        track_id: str,
        album_id: str,
        max_bytes: int,
    ) -> Path:
        header = _cookie_header(cookies)
        url, preview = await self._download_info_url(track_id, album_id, header)
        if preview:
            raise SourceAccessFailure(
                SourceAccessFailureKind.AUTH_REQUIRED,
                "Yandex Music preview only",
                scope=FailureScope.PROFILE,
                retryable=False,
            )
        await self._download_to(url, target, max_bytes)
        return target

    async def _oauth_download_url(self, track_id: str, album_id: str) -> str:
        if self.quality == "lossless":
            headers = {
                **META_HEADERS,
                "x-yandex-music-client": DESKTOP_CLIENT,
                "authorization": f"OAuth {self.oauth_token}",
            }
            try:
                payload = await _get_json(
                    self.client,
                    _file_info_url(track_id, quality="lossless", codecs="flac", transports="raw"),
                    headers=headers,
                )
                found = _extract_file_info_url(payload)
                if found:
                    return found
            except (SafeHttpError, ValueError):
                pass
        headers = {
            **META_HEADERS,
            "x-yandex-music-client": DESKTOP_CLIENT,
            "authorization": f"OAuth {self.oauth_token}",
        }
        try:
            payload = await _get_json(
                self.client,
                _file_info_url(track_id, quality="hq", codecs="mp3", transports="raw"),
                headers=headers,
            )
            found = _extract_file_info_url(payload)
            if found:
                return found
        except (SafeHttpError, ValueError):
            pass
        url, preview = await self._download_info_url(track_id, album_id, "", oauth=True)
        if preview:
            raise PermanentJobError("Трек доступен только в превью.", "music_preview_only")
        return url

    async def _download_info_url(
        self,
        track_id: str,
        album_id: str,
        cookie_header: str,
        *,
        oauth: bool = False,
    ) -> tuple[str, bool]:
        reference = f"{track_id}:{album_id}" if album_id else track_id
        headers = dict(META_HEADERS)
        if cookie_header:
            headers["cookie"] = cookie_header
        if oauth and self.oauth_token:
            headers["authorization"] = f"OAuth {self.oauth_token}"
        payload = await _get_json(
            self.client,
            f"{API_BASE}/tracks/{reference}/download-info?hq=1",
            headers=headers,
        )
        results = _list(payload.get("result"))
        item = (
            cast(dict[str, Any], results[0]) if results and isinstance(results[0], dict) else None
        )
        if item is None:
            raise PermanentJobError("Яндекс Музыка не вернула ссылку.", "music_not_found")
        preview = bool(item.get("preview"))
        info_url = _clean(item.get("downloadInfoUrl"))
        if not info_url:
            raise PermanentJobError("Яндекс Музыка не вернула ссылку.", "music_not_found")
        xml_text = await _get_text(
            self.client,
            info_url,
            headers=headers,
        )
        try:
            root = await asyncio.to_thread(ET.fromstring, xml_text)  # nosec B314
        except ET.ParseError as exc:
            raise PermanentJobError("Некорректный ответ Яндекс Музыки.", "music_not_found") from exc
        media_host = _clean(root.findtext("host"))
        path = _clean(root.findtext("path"))
        timestamp = _clean(root.findtext("ts"))
        signature = _clean(root.findtext("s"))
        if not media_host or not path or not timestamp or not signature:
            raise PermanentJobError("Неполные данные файла Яндекс Музыки.", "music_not_found")
        key = _download_key(path, signature)
        return (
            f"https://{media_host}/get-mp3/{key}/{timestamp}{path}?track-id={track_id}",
            preview,
        )

    async def _download_to(self, url: str, target: Path, max_bytes: int) -> None:
        try:
            async with self.client.fetch_stream(
                url,
                max_bytes=max_bytes,
                validate_destination=_validate_media_destination,
                headers={"referer": "https://music.yandex.ru/"},
            ) as response:
                content_type = response.content_type or ""
                if content_type and not (
                    content_type.startswith("audio/")
                    or content_type in {"application/octet-stream", "binary/octet-stream"}
                ):
                    raise PermanentJobError(
                        "Яндекс Музыка вернула не аудиофайл.", "music_audio_invalid"
                    )
                await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
                with target.open("wb") as file:
                    async for chunk in response.chunks:
                        await asyncio.to_thread(file.write, chunk)
        except Exception:
            await asyncio.to_thread(target.unlink, missing_ok=True)
            raise

    async def _transcode_to_mp3(self, path: Path, max_bytes: int, temp_files: list[Path]) -> Path:
        if self.ffmpeg is None:
            raise PermanentJobError("Нужен ffmpeg для преобразования аудио.", "music_audio_invalid")
        converted = self.storage.temporary_path(".mp3")
        temp_files.append(converted)
        try:
            await self.ffmpeg.run(
                [
                    "-y",
                    "-i",
                    str(path),
                    "-vn",
                    "-codec:a",
                    "libmp3lame",
                    "-b:a",
                    "320k",
                    str(converted),
                ],
                output=converted,
            )
        except FfmpegError as exc:
            raise PermanentJobError(
                "Не удалось преобразовать аудио.", "music_audio_invalid"
            ) from exc
        if await asyncio.to_thread(lambda: converted.stat().st_size) > max_bytes:
            raise PermanentJobError("Аудиофайл превышает лимит.", "music_audio_too_large")
        return converted

    async def _search_external(
        self,
        query: str,
        title: str,
        artist: str,
        duration_ms: int,
        target: Path,
        max_bytes: int,
        temp_files: list[Path],
    ) -> Path | None:
        runner = self.yt_dlp_runner
        if runner is None or not query:
            return None
        for prefix, count, source_key in (
            ("ytsearch8:", 8, "youtube"),
            ("scsearch6:", 6, "soundcloud"),
        ):
            found = await self._search_source(
                runner,
                prefix,
                count,
                source_key,
                query,
                title,
                artist,
                duration_ms,
                target,
                max_bytes,
                temp_files,
            )
            if found is not None:
                return found
        return None

    async def _search_source(
        self,
        runner: YtDlpRunner,
        prefix: str,
        count: int,
        source_key: str,
        query: str,
        wanted_title: str,
        wanted_artist: str,
        duration_ms: int,
        target: Path,
        max_bytes: int,
        temp_files: list[Path],
    ) -> Path | None:
        async def operation(cookies_file: Path | None) -> Path:
            data = await runner.extract(
                f"{prefix}{query}",
                playlist_end=count,
                cookies_file=cookies_file,
                flat_playlist=True,
            )
            entry = self._pick_entry(data.get("entries"), wanted_title, wanted_artist, duration_ms)
            if entry is None:
                raise _NoMatchError()
            with tempfile.TemporaryDirectory(prefix="mybots-ym-search-") as directory:
                output = Path(directory)
                try:
                    downloaded = await runner.download(
                        entry,
                        mode="audio",
                        output_dir=output,
                        max_bytes=max_bytes,
                        cookies_file=cookies_file,
                    )
                except Exception as exc:
                    raise RuntimeError("external audio download failed") from exc
                data_bytes = await asyncio.to_thread(downloaded.read_bytes)
                if len(data_bytes) > max_bytes:
                    raise _NoMatchError()
                await asyncio.to_thread(target.write_bytes, data_bytes)
            return target

        access = self.source_access
        try:
            return await operation(None)
        except _NoMatchError:
            return None
        except Exception:
            pass
        if access is None:
            return None
        try:
            path, _ = await access.execute_access(
                source_key,
                SourceAuthPolicy.COOKIE_POOL_ONLY,
                operation,
                persist_source_cooldown=False,
            )
            return path
        except Exception:
            return None

    @staticmethod
    def _pick_entry(
        entries_value: object,
        wanted_title: str,
        wanted_artist: str,
        duration_ms: int,
    ) -> str | None:
        entries = _list(entries_value)
        tokens = {
            token
            for token in f"{wanted_title} {wanted_artist}".lower().replace("-", " ").split()
            if len(token) >= 3 and token.isalnum()
        }
        best: tuple[int, int, int, str] | None = None
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            row = cast(dict[str, Any], entry)
            url = _clean(row.get("url")) or _clean(row.get("webpage_url"))
            if not url.startswith("https://"):
                identifier = _clean(row.get("id"))
                if identifier and prefix_host(row) == "youtube":
                    url = f"https://www.youtube.com/watch?v={identifier}"
                elif identifier and prefix_host(row) == "soundcloud":
                    url = _clean(row.get("webpage_url"))
            if not url.startswith("https://"):
                continue
            duration = row.get("duration")
            candidate_ms = int(float(duration) * 1000) if isinstance(duration, (int, float)) else 0
            outside = 0
            diff = 0
            if duration_ms > 0 and candidate_ms > 0:
                diff = abs(candidate_ms - duration_ms)
                tolerance = max(7000, int(duration_ms * 0.08))
                outside = 0 if diff <= tolerance else 1
            elif duration_ms > 0:
                outside = 1
            title_text = f"{_clean(row.get('title'))} {_clean(row.get('channel'))} {_clean(row.get('uploader'))}".lower()
            overlap = sum(1 for token in tokens if token in title_text)
            if tokens and overlap == 0 and duration_ms > 0 and outside:
                continue
            rank = (outside, -overlap, diff, url)
            if best is None or rank < best:
                best = rank
        return best[3] if best is not None else None


def prefix_host(row: dict[str, Any]) -> str:
    ie_key = _clean(row.get("ie_key")).lower()
    if "youtube" in ie_key:
        return "youtube"
    if "soundcloud" in ie_key:
        return "soundcloud"
    url = _clean(row.get("url"))
    if "youtube.com" in url or "youtu.be" in url:
        return "youtube"
    if "soundcloud.com" in url:
        return "soundcloud"
    return ""
