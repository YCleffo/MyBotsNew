"""SoundCloud and Spotify download adapters with YouTube audio fallback."""

from __future__ import annotations

import hashlib
import html
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import unquote, urlsplit

from mybots.core.errors import PermanentJobError
from mybots.sources.access.models import (
    AuthProfileRef,
    FailureScope,
    SourceAccessFailure,
    SourceAccessFailureKind,
    SourceAuthPolicy,
)
from mybots.sources.backends.yt_dlp import YtDlpError, YtDlpExecutionError
from mybots.sources.bookmarks import SERVICES
from mybots.sources.fetch import FetchSpec
from mybots.sources.models import (
    DownloadContext,
    MediaVariant,
    NormalizedSource,
    ResolvedContent,
    ResolvedItem,
)
from mybots.storage.http import SafeHttpClient, UnsafeDestinationError

if TYPE_CHECKING:
    from mybots.sources.access.service import SourceAccessService
    from mybots.sources.backends.yt_dlp import YtDlpRunner

MAX_COLLECTION_ITEMS = 40
SEARCH_RESULTS = 6
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/142.0.0.0 YaBrowser/25.12.0.0 Safari/537.36"
)
SPOTIFY_HOSTS = {"open.spotify.com", "spotify.link", "spotify.app.link"}
_EMBED_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
_META_TAG = re.compile(r"<meta\b[^>]*>", re.I)
_META_ATTR = re.compile(r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(['"])(.*?)\2""", re.S)


class _NoMatchError(Exception):
    pass


def _clean(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _object(value: object) -> dict[str, Any] | None:
    return cast(dict[str, Any], value) if isinstance(value, dict) else None


def _list(value: object) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else []


def _duration_ms(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = int(value)
        if number <= 0:
            return None
        return number if number >= 10_000 else number * 1000
    if isinstance(value, str) and value.strip().isdigit():
        return _duration_ms(int(value.strip()))
    return None


def _validate_spotify(url: str) -> None:
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.hostname not in SPOTIFY_HOSTS
        or parts.username
        or parts.password
        or parts.port not in (None, 443)
    ):
        raise UnsafeDestinationError("unexpected Spotify destination")


def _entry_url(row: dict[str, Any]) -> str:
    for key in ("webpage_url", "original_url", "permalink_url", "url"):
        value = _clean(row.get(key))
        if value.startswith("https://") or value.startswith("http://"):
            return value
    return ""


def _pick_audio_entry(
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
        row = _object(entry)
        if row is None:
            continue
        url = _entry_url(row)
        if not url.startswith("https://"):
            continue
        duration = row.get("duration")
        candidate_ms = int(float(duration) * 1000) if isinstance(duration, (int, float)) else 0
        outside = 0
        diff = 0
        if duration_ms > 0 and candidate_ms > 0:
            diff = abs(candidate_ms - duration_ms)
            outside = 0 if diff <= max(7000, int(duration_ms * 0.08)) else 1
        elif duration_ms > 0:
            outside = 1
        haystack = (
            f"{_clean(row.get('title'))} {_clean(row.get('channel'))} {_clean(row.get('uploader'))}"
        ).lower()
        overlap = sum(1 for token in tokens if token in haystack)
        if tokens and overlap == 0 and outside:
            continue
        rank = (outside, -overlap, diff, url)
        if best is None or rank < best:
            best = rank
    return best[3] if best is not None else None


@dataclass(frozen=True, slots=True)
class _Candidate:
    url: str
    profile: AuthProfileRef | None


async def _search_audio(
    runner: YtDlpRunner,
    access: SourceAccessService | None,
    *,
    query: str,
    title: str,
    artist: str,
    duration_ms: int | None,
) -> _Candidate | None:
    expected = duration_ms or 0

    async def operation(cookies: Path | None) -> str:
        data = await runner.extract(
            f"ytsearch{SEARCH_RESULTS}:{query}",
            playlist_end=SEARCH_RESULTS,
            cookies_file=cookies,
            flat_playlist=True,
        )
        found = _pick_audio_entry(data.get("entries"), title, artist, expected)
        if found is None:
            raise _NoMatchError()
        return found

    if access is not None:
        try:
            url, profile = await access.execute_access(
                "youtube",
                SourceAuthPolicy.COOKIE_POOL_ONLY,
                operation,
                persist_source_cooldown=False,
            )
            return _Candidate(url, profile)
        except _NoMatchError:
            return None
        except Exception:
            pass
    try:
        url = await operation(None)
        return _Candidate(url, None)
    except Exception:
        return None


class SoundCloudAdapter:
    key = "soundcloud"
    title, hosts = SERVICES["soundcloud"]

    def __init__(
        self,
        runner: YtDlpRunner,
        access: SourceAccessService | None,
        limit: int,
    ) -> None:
        self.runner = runner
        self.access = access
        self.limit = limit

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
            or parts.scheme not in {"http", "https"}
            or parts.username
            or parts.password
            or parts.port not in (None, 80, 443)
            or not path
            or len(path) > 700
            or "\\" in path
            or any(piece in (".", "..") for piece in unquote(path).split("/"))
        ):
            raise PermanentJobError("Invalid SoundCloud URL", "soundcloud_url_invalid")
        canonical = f"https://{parts.hostname}{path}"
        identifier = hashlib.sha256(canonical.encode()).hexdigest()[:40]
        return NormalizedSource(canonical, canonical, identifier, self.key)

    async def resolve(self, context: DownloadContext) -> ResolvedContent:
        if context.action not in {"auto", "audio", "document", "all"}:
            raise PermanentJobError(
                "По ссылке SoundCloud доступно только аудио.", "soundcloud_audio_only"
            )
        url = context.normalized_url
        playlist_hint = "/sets/" in urlsplit(url).path

        async def operation(cookies: Path | None) -> dict[str, Any]:
            try:
                return await self.runner.extract(
                    url,
                    playlist_end=MAX_COLLECTION_ITEMS if playlist_hint else None,
                    cookies_file=cookies,
                )
            except YtDlpExecutionError as exc:
                text = exc.stderr.lower()
                if any(
                    marker in text
                    for marker in (
                        "login",
                        "log in",
                        "sign in",
                        "private",
                        "cookie",
                        "401",
                        "403",
                        "authentication",
                    )
                ):
                    raise SourceAccessFailure(
                        SourceAccessFailureKind.AUTH_REQUIRED,
                        "SoundCloud requires authentication",
                        scope=FailureScope.PROFILE,
                        retryable=False,
                    ) from exc
                raise

        used_profile: AuthProfileRef | None = None
        try:
            if self.access is not None:
                info, used_profile = await self.access.execute_access(
                    self.key,
                    SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL,
                    operation,
                    preferred_profile_id=context.preferred_auth_profile_id,
                    persist_source_cooldown=False,
                )
            else:
                info = await operation(None)
        except SourceAccessFailure:
            raise
        except (YtDlpError, OSError, ValueError) as exc:
            raise PermanentJobError(
                "Не удалось прочитать ссылку SoundCloud.", "soundcloud_metadata_unavailable"
            ) from exc

        raw_entries: object = info.get("entries")
        if info.get("_type") == "playlist" or isinstance(raw_entries, list):
            items: list[ResolvedItem] = []
            for entry in _list(cast(object, raw_entries)):
                row = _object(entry)
                if row is None:
                    continue
                entry_url = _entry_url(row) or url
                item = self._item(
                    position=len(items) + 1,
                    source_url=context.normalized_url,
                    media_url=entry_url,
                    info=row,
                    profile=used_profile,
                )
                items.append(item)
            if not items:
                raise PermanentJobError(
                    "В плейлисте SoundCloud нет треков.", "soundcloud_not_found"
                )
            return ResolvedContent(
                self.key,
                context.normalized_url,
                hashlib.sha256(url.encode()).hexdigest()[:40],
                "collection",
                title=_clean(info.get("title"))[:1000] or "SoundCloud",
                description=f"Плейлист · {len(items)} треков · SoundCloud",
                author=_clean(info.get("uploader") or info.get("channel"))[:255] or None,
                metadata={"url": context.normalized_url, "content_kind": "soundcloud"},
                items=items[:MAX_COLLECTION_ITEMS],
                collection_kind="playlist",
                max_total_bytes=None,
                auth_profile=used_profile,
            )
        media_url = _entry_url(info) or url
        item = self._item(
            position=1,
            source_url=context.normalized_url,
            media_url=media_url,
            info=info,
            profile=used_profile,
        )
        artist_value = item.metadata.get("artist")
        return ResolvedContent(
            self.key,
            context.normalized_url,
            hashlib.sha256(url.encode()).hexdigest()[:40],
            "single",
            title=item.title,
            description="Трек · SoundCloud",
            author=artist_value if isinstance(artist_value, str) else None,
            metadata={"url": context.normalized_url, "content_kind": "soundcloud"},
            items=[item],
            max_total_bytes=self.limit,
            auth_profile=used_profile,
        )

    def _item(
        self,
        *,
        position: int,
        source_url: str,
        media_url: str,
        info: dict[str, Any],
        profile: AuthProfileRef | None,
    ) -> ResolvedItem:
        identifier = _clean(info.get("id")) or hashlib.sha256(media_url.encode()).hexdigest()[:16]
        title = _clean(info.get("title"))[:1000] or "SoundCloud"
        artist = _clean(info.get("uploader") or info.get("artist") or info.get("channel"))[:255]
        duration_ms = _duration_ms(info.get("duration"))
        thumbnail = _clean(info.get("thumbnail"))
        spec = FetchSpec(
            "yt_dlp",
            media_url,
            f"soundcloud_{identifier}.mp3",
            metadata={"acquisition_mode": "audio"},
            max_bytes=self.limit,
            auth_profile=profile,
            source_key=self.key,
        )
        variant = MediaVariant(
            format_id=f"soundcloud_{identifier}",
            protocol="https",
            mime="audio/mpeg",
            container="mp3",
            codec="mp3",
            duration_ms=duration_ms,
            kind="audio",
            asset_role="audio",
            fetch_spec=spec,
        )
        metadata: dict[str, Any] = {
            "url": source_url,
            "content_kind": "soundcloud",
            "source_url": media_url,
        }
        if artist:
            metadata["artist"] = artist
        return ResolvedItem(
            position,
            f"soundcloud:{identifier}",
            "audio",
            title=title,
            duration_ms=duration_ms,
            thumbnail=thumbnail or None,
            variants=[variant],
            metadata=metadata,
        )


class SpotifyAdapter:
    key = "spotify"
    title, hosts = SERVICES["spotify"]

    def __init__(
        self,
        client: SafeHttpClient,
        runner: YtDlpRunner,
        access: SourceAccessService | None,
        limit: int,
    ) -> None:
        self.client = client
        self.runner = runner
        self.access = access
        self.limit = limit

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
            or parts.scheme not in {"http", "https"}
            or parts.username
            or parts.password
            or parts.port not in (None, 80, 443)
            or not path
            or len(path) > 700
            or "\\" in path
            or any(piece in (".", "..") for piece in unquote(path).split("/"))
        ):
            raise PermanentJobError("Invalid Spotify URL", "spotify_url_invalid")
        canonical = f"https://{parts.hostname}{path}"
        identifier = hashlib.sha256(canonical.encode()).hexdigest()[:40]
        return NormalizedSource(canonical, canonical, identifier, self.key)

    async def resolve(self, context: DownloadContext) -> ResolvedContent:
        if context.action not in {"auto", "audio", "document", "all"}:
            raise PermanentJobError(
                "По ссылке Spotify доступно только аудио.", "spotify_audio_only"
            )
        final_url = await self._resolve_short_url(context.normalized_url)
        kind, spotify_id = self._parse(final_url)
        if kind is None or spotify_id is None:
            raise PermanentJobError("Не удалось распознать ссылку Spotify.", "spotify_url_invalid")
        entity, cover = await self._embed(kind, spotify_id)
        if kind == "track":
            title = _clean(entity.get("title") or entity.get("name"))[:1000] or "Spotify"
            artist = self._artists(entity)
            duration_ms = _duration_ms(entity.get("duration"))
            candidate = await _search_audio(
                self.runner,
                self.access,
                query=f"{artist} - {title}".strip(" -"),
                title=title,
                artist=artist,
                duration_ms=duration_ms,
            )
            if candidate is None:
                raise PermanentJobError(
                    "Не удалось найти полную запись трека Spotify.", "spotify_not_found"
                )
            item = self._item(
                position=1,
                spotify_id=spotify_id,
                title=title,
                artist=artist,
                duration_ms=duration_ms,
                thumbnail=cover,
                source_url=context.normalized_url,
                candidate=candidate,
            )
            return ResolvedContent(
                self.key,
                context.normalized_url,
                f"spotify:track:{spotify_id}",
                "single",
                title=title,
                description="Трек · Spotify",
                author=artist or None,
                metadata={"url": context.normalized_url, "content_kind": "spotify"},
                items=[item],
                max_total_bytes=self.limit,
                auth_profile=candidate.profile,
            )

        rows = _list(entity.get("trackList"))[:MAX_COLLECTION_ITEMS]
        items: list[ResolvedItem] = []
        for row_value in rows:
            row = _object(row_value)
            if row is None:
                continue
            title = _clean(row.get("title") or row.get("name"))[:1000]
            if not title:
                continue
            artist = _clean(row.get("subtitle"))[:255]
            duration_ms = _duration_ms(row.get("duration"))
            candidate = await _search_audio(
                self.runner,
                self.access,
                query=f"{artist} - {title}".strip(" -"),
                title=title,
                artist=artist,
                duration_ms=duration_ms,
            )
            if candidate is None:
                continue
            track_id = self._track_id(row) or f"{spotify_id}_{len(items) + 1}"
            items.append(
                self._item(
                    position=len(items) + 1,
                    spotify_id=track_id,
                    title=title,
                    artist=artist,
                    duration_ms=duration_ms,
                    thumbnail=cover,
                    source_url=context.normalized_url,
                    candidate=candidate,
                )
            )
        if not items:
            raise PermanentJobError(
                "Не удалось найти полные записи треков Spotify.", "spotify_not_found"
            )
        entity_title = _clean(entity.get("name") or entity.get("title"))[:1000] or "Spotify"
        author = _clean(entity.get("subtitle"))[:255] or None
        label = "Альбом" if kind == "album" else "Плейлист"
        return ResolvedContent(
            self.key,
            context.normalized_url,
            f"spotify:{kind}:{spotify_id}",
            "collection",
            title=entity_title,
            description=f"{label} · {len(items)} треков · Spotify",
            author=author,
            metadata={"url": context.normalized_url, "content_kind": "spotify"},
            items=items,
            collection_kind="playlist",
            max_total_bytes=None,
            auth_profile=items[0].variants[0].fetch_spec.auth_profile
            if items and items[0].variants and items[0].variants[0].fetch_spec
            else None,
        )

    async def _resolve_short_url(self, url: str) -> str:
        host = urlsplit(url).hostname
        if host == "open.spotify.com":
            return url
        async with self.client.fetch_stream(
            url,
            max_bytes=1024,
            validate_destination=_validate_spotify,
            headers={"user-agent": BROWSER_UA},
        ) as response:
            return response.url

    @staticmethod
    def _parse(url: str) -> tuple[str | None, str | None]:
        parts = urlsplit(url)
        if parts.hostname not in SPOTIFY_HOSTS:
            return None, None
        path = unquote(parts.path).strip("/")
        pieces = path.split("/")
        if pieces and pieces[0].startswith("intl-"):
            pieces = pieces[1:]
        if len(pieces) >= 2 and pieces[0] in {"track", "album", "playlist"}:
            identifier = pieces[1]
            if re.fullmatch(r"[A-Za-z0-9]{1,64}", identifier):
                return pieces[0], identifier
        return None, None

    @staticmethod
    def _track_id(row: dict[str, Any]) -> str | None:
        uri = _clean(row.get("uri"))
        match = re.fullmatch(r"spotify:track:([A-Za-z0-9]{1,64})", uri)
        if match:
            return match.group(1)
        identifier = _clean(row.get("id"))
        return identifier if re.fullmatch(r"[A-Za-z0-9]{1,64}", identifier) else None

    @staticmethod
    def _artists(entity: dict[str, Any]) -> str:
        names: list[str] = []
        for entry in _list(entity.get("artists")):
            row = _object(entry)
            if row is not None:
                name = _clean(row.get("name"))
                if name:
                    names.append(name)
        if not names:
            subtitle = _clean(entity.get("subtitle"))
            if subtitle:
                names.append(subtitle)
        return ", ".join(names)[:255]

    async def _embed(self, kind: str, spotify_id: str) -> tuple[dict[str, Any], str]:
        url = f"https://open.spotify.com/embed/{kind}/{spotify_id}"
        try:
            async with self.client.fetch_stream(
                url,
                max_bytes=3 * 1024 * 1024,
                validate_destination=_validate_spotify,
                headers={"user-agent": BROWSER_UA, "accept-language": "ru,en;q=0.8"},
            ) as response:
                body = b"".join([chunk async for chunk in response.chunks])
        except Exception as exc:
            raise PermanentJobError(
                "Не удалось прочитать карточку Spotify.", "spotify_metadata_unavailable"
            ) from exc
        page = body.decode("utf-8", errors="replace")
        match = _EMBED_DATA.search(page)
        if not match:
            raise PermanentJobError(
                "Не удалось прочитать карточку Spotify.", "spotify_metadata_unavailable"
            )
        try:
            parsed = json.loads(match.group(1))
            entity = parsed["props"]["pageProps"]["state"]["data"]["entity"]
        except (ValueError, KeyError, TypeError) as exc:
            raise PermanentJobError(
                "Не удалось прочитать карточку Spotify.", "spotify_metadata_unavailable"
            ) from exc
        entity_obj = _object(entity)
        if entity_obj is None:
            raise PermanentJobError(
                "Не удалось прочитать карточку Spotify.", "spotify_metadata_unavailable"
            )
        cover = ""
        for tag in _META_TAG.findall(page):
            attrs = {
                attrs_match.group(1).lower(): html.unescape(attrs_match.group(3))
                for attrs_match in _META_ATTR.finditer(tag)
            }
            prop = (attrs.get("property") or attrs.get("name") or "").lower()
            if prop in {"og:image", "twitter:image"} and attrs.get("content"):
                cover = attrs["content"]
                break
        if not cover:
            for key in ("coverArt", "image", "thumbnail"):
                raw = entity_obj.get(key)
                if isinstance(raw, str) and raw.startswith("https://"):
                    cover = raw
                    break
        return entity_obj, cover

    def _item(
        self,
        *,
        position: int,
        spotify_id: str,
        title: str,
        artist: str,
        duration_ms: int | None,
        thumbnail: str,
        source_url: str,
        candidate: _Candidate,
    ) -> ResolvedItem:
        spec = FetchSpec(
            "yt_dlp",
            candidate.url,
            f"spotify_{spotify_id}.mp3",
            metadata={"acquisition_mode": "audio"},
            max_bytes=self.limit,
            auth_profile=candidate.profile,
            source_key="youtube" if candidate.profile is not None else None,
        )
        variant = MediaVariant(
            format_id=f"spotify_{spotify_id}",
            protocol="https",
            mime="audio/mpeg",
            container="mp3",
            codec="mp3",
            duration_ms=duration_ms,
            kind="audio",
            asset_role="audio",
            fetch_spec=spec,
        )
        metadata: dict[str, Any] = {
            "url": source_url,
            "content_kind": "spotify",
            "source_url": candidate.url,
        }
        if artist:
            metadata["artist"] = artist
        return ResolvedItem(
            position,
            f"spotify:{spotify_id}",
            "audio",
            title=title,
            duration_ms=duration_ms,
            thumbnail=thumbnail or None,
            variants=[variant],
            metadata=metadata,
        )
