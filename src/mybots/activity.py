"""Activity shared by the operator journal and owner reports. Never log message bodies."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.logging import sanitize_url
from mybots.sources.bookmarks import SERVICES, track_link
from mybots.sources.instagram.urls import parse_url as instagram_url
from mybots.sources.public_video.catalog import parse_url as public_video_url


# Keep public resource IDs only. Do not copy arbitrary CDN paths, query strings
# or tokens from submitted links. Share this logic with the source adapters.
def public_source(url: str | None) -> str:
    if not url or len(url) > 4096:
        return ""
    try:
        clean = sanitize_url(url)
        parts = urlsplit(clean)
        host = parts.hostname or ""
        if parts.scheme not in ("http", "https") or not re.fullmatch(r"[a-z0-9.-]{1,253}", host):
            return ""
        query = urlsplit(url).query
    except ValueError:
        return ""
    domain = host.removeprefix("www.").removeprefix("m.")
    path = parts.path
    try:
        if domain in ("instagram.com", "instagr.am"):
            return instagram_url(clean).url
        if domain == "youtube.com":
            params = parse_qs(query, max_num_fields=64)
            if path == "/watch":
                key = params.get("v", [""])[0]
                if re.fullmatch(r"[\w-]{11}", key, re.ASCII):
                    return f"https://youtu.be/{key}"
            if path == "/playlist":
                key = params.get("list", [""])[0]
                if re.fullmatch(r"[\w-]{2,128}", key, re.ASCII):
                    return f"https://www.youtube.com/playlist?list={key}"
            if path.rstrip("/").endswith(("/community", "/posts")):
                key = params.get("lb", [""])[0]
                if re.fullmatch(r"[\w-]{3,128}", key, re.ASCII):
                    return f"https://www.youtube.com/post/{key}"
            if re.fullmatch(r"/(?:shorts|live|post|embed)/[\w-]{3,128}/?", path, re.ASCII):
                return f"https://{host}{path}"
        if domain == "youtu.be" and re.fullmatch(r"/[\w-]{11}/?", path, re.ASCII):
            return f"https://youtu.be{path}"
        if domain == "vk.com" and re.fullmatch(r"/(?:wall|audio)-?\d+_\d+/?", path, re.ASCII):
            return f"https://{host}{path}"
        if domain == "tiktok.com" and re.fullmatch(
            r"/@[\w.-]{1,128}/photo/\d{5,25}/?", path, re.ASCII
        ):
            return f"https://{host}{path}"
        if track := track_link(clean):
            return track.url
        if host == "open.spotify.com" and re.fullmatch(
            r"/(?:intl-[a-z]+/)?(?:album|playlist)/[\w-]{1,64}/?", path, re.ASCII
        ):
            return f"https://{host}{path}"
        if host in SERVICES["yandex_music"][1] and re.fullmatch(
            r"/(?:album/\d+|users/[\w.-]{1,64}/playlists/\d+)/?", path, re.ASCII
        ):
            return f"https://{host}{path}"
        if domain == "soundcloud.com" and re.fullmatch(
            r"/[\w-]{1,120}/sets/[\w-]{1,180}/?", path, re.ASCII
        ):
            return f"https://{host}{path}"
        if domain == "deezer.com" and re.fullmatch(r"/track/[0-9]{1,20}", path):
            return f"https://{host}{path}"
        if host == "music.apple.com" and re.fullmatch(r"/us/album/[0-9]{1,20}", path):
            key = parse_qs(query, max_num_fields=64).get("i", [""])[0]
            if re.fullmatch(r"[0-9]{1,20}", key):
                return f"https://{host}{path}?i={key}"
        # VK and Facebook may carry the post identifier in the query. The
        # adapter reconstructs a public URL from validated components only.
        return public_video_url(parts._replace(query=query).geturl()).url
    except ValueError:
        return host


def safe_code(value: str | None, default: str = "") -> str:
    return value if value and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", value) else default


def size_label(size: int) -> str:
    if size < 1024:
        return f"{size} Б"
    if size < 1048576:
        return f"{size / 1024:.1f} КБ"
    return f"{size / 1048576:.2f} МБ"


@dataclass(frozen=True, slots=True)
class Activity:
    at: datetime
    uid: int | None
    username: str | None
    source: str
    action: str
    result: str
    url: str = ""
    files: int = 0
    size: int | None = None
    error: str = ""

    @property
    def source_url(self) -> str:
        if not self.url or self.url.startswith("https://"):
            return self.url
        return f"https://{self.url}/"

    @property
    def source_label(self) -> str:
        if not self.url:
            return ""
        return "Источник" if self.url.startswith("https://") else "Источник (сайт)"

    def fields(self) -> list[str]:
        return [
            self.at.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),
            str(self.uid or "—"),
            safe_code(self.username),
            self.source,
            self.action,
            self.result,
            str(self.files),
            str(self.size) if self.size is not None else "",
            self.error,
            self.source_label,
            self.source_url,
        ]

    def description(self) -> str:
        name = safe_code(self.username)
        user = f"{self.uid or 'система'}" + (f" @{name}" if name else "")
        size = f"файлов {self.files}" if self.files else ""
        if self.files and self.size is not None:
            size += f" · {size_label(self.size)}"
        return " | ".join(
            filter(
                None,
                [
                    self.at.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
                    user,
                    self.source,
                    self.action,
                    self.result,
                    size,
                    self.error,
                ],
            )
        )

    def line(self) -> str:
        detail = self.description()
        return f"{detail} | {self.source_label} → {self.source_url}" if self.url else detail


# Each delivery item belongs to one source link. Reused media can have many origins.
# Prefer the actual video note size to the size of the video before encoding.
_LINKS = """
SELECT r.id AS request_id, r.created_at AS at, t.telegram_user_id AS uid, t.username,
       coalesce(s.key, 'web') AS source,
       CASE WHEN d.kind='video_note' THEN 'кружок'
            WHEN i.action='document' THEN 'файл'
            ELSE coalesce(f.kinds, i.action::text) END AS action,
       coalesce(i.normalized_url, i.original_url) AS url,
       CASE WHEN i.status='failed' THEN coalesce(i.error_code, 'download_failed')
            WHEN d.status='failed' THEN coalesce(d.last_error_code, 'delivery_failed')
            ELSE f.error END AS error,
       CASE WHEN i.status='failed' OR d.status='failed' OR f.error IS NOT NULL THEN 'ошибка'
            WHEN i.status='cancelled' OR d.status='cancelled' THEN 'отменено'
            WHEN f.files>0 THEN 'отправлено'
            WHEN d.status='sent' THEN 'ответ без файла'
            WHEN i.status='completed' AND d.id IS NULL THEN 'обработано'
            ELSE 'в очереди или в работе' END AS result,
       f.files, f.size
FROM downloads.requests r
JOIN downloads.request_items i ON i.request_id=r.id
JOIN core.telegram_identities t ON t.user_id=r.user_id
LEFT JOIN sources.sources s ON s.id=i.source_id
LEFT JOIN delivery.deliveries d ON d.download_request_id=r.id AND d.target_kind='telegram'
LEFT JOIN LATERAL (
    SELECT count(*) FILTER (WHERE di.status='sent') AS files,
           string_agg(DISTINCT CASE a.media_kind WHEN 'video' THEN 'видео' WHEN 'audio' THEN 'аудио'
               WHEN 'image' THEN 'фото' WHEN 'animation' THEN 'анимация' ELSE 'файл' END, ' + ')
               FILTER (WHERE di.status='sent') AS kinds,
           coalesce(sum(coalesce((di.response_metadata #>> '{video_note,file_size}')::bigint,
                                 a.size_bytes)) FILTER (WHERE di.status='sent'), 0) AS size,
           max(coalesce(di.last_error_code,'delivery_failed')) FILTER (WHERE di.status='failed') AS error
    FROM delivery.delivery_items di JOIN media.assets a ON a.id=di.asset_id
    WHERE di.delivery_id=d.id AND (r.item_count=1 OR i.id=(
        SELECT ri.id FROM media.origins o JOIN downloads.request_items ri ON ri.id=o.request_item_id
        WHERE o.media_item_id=a.media_item_id AND ri.request_id=r.id
        ORDER BY ri.position LIMIT 1))
) f ON true
WHERE (CAST(:uid AS bigint) IS NULL OR t.telegram_user_id=:uid)
  AND (NOT :day OR r.created_at>=now()-interval '24 hours')
  AND (CAST(:delivery AS uuid) IS NULL OR d.id=:delivery)
"""


async def overview(db: AsyncSession, uid: int | None, day: bool) -> list[str]:
    """Count inbox messages and channel copies separately from link deliveries."""
    row = (
        await db.execute(
            text("""
        WITH incoming AS (
          SELECT t.telegram_user_id, ltrim(coalesce(u.raw_payload #>> '{message,text}',
                 u.raw_payload #>> '{message,caption}')) AS body
          FROM telegram.updates u JOIN core.telegram_identities t
            ON t.telegram_user_id::text=u.raw_payload #>> '{message,from,id}'
          WHERE u.status='processed' AND u.raw_payload #>> '{message,chat,type}'='private'
            AND (CAST(:uid AS bigint) IS NULL OR t.telegram_user_id=:uid)
            AND (NOT :day OR u.received_at>=now()-interval '24 hours')
        )
        SELECT count(DISTINCT telegram_user_id),count(*),count(*) FILTER (WHERE body LIKE '/%'),
          (SELECT count(*) FROM delivery.deliveries d JOIN core.telegram_identities t ON t.user_id=d.user_id
           WHERE d.status='sent' AND d.target_kind='mirror'
             AND (CAST(:uid AS bigint) IS NULL OR t.telegram_user_id=:uid)
             AND (NOT :day OR d.sent_at>=now()-interval '24 hours'))
        FROM incoming
    """),
            {"uid": uid, "day": day},
        )
    ).one()
    return [str(value) for value in row]


async def totals(db: AsyncSession, uid: int | None, day: bool) -> list[list[str]]:
    rows = await db.execute(
        text(
            """
        SELECT coalesce(source,'Всего'),count(DISTINCT uid),count(DISTINCT request_id),
          count(*),count(*) FILTER (WHERE files>0),sum(files),sum(size),count(error)
        FROM ("""
            + _LINKS
            + """) links GROUP BY GROUPING SETS ((),(source))
        ORDER BY grouping(source) DESC,count(*) DESC,source
    """
        ),
        {"uid": uid, "day": day, "delivery": None},
    )
    return [[str(value or 0) for value in row] for row in rows]


async def links(
    db: AsyncSession,
    uid: int | None,
    limit: int,
    *,
    errors: bool = False,
    delivery: UUID | None = None,
) -> list[Activity]:
    rows = await db.execute(
        text(
            "SELECT * FROM ("
            + _LINKS
            + """) links
        WHERE NOT :errors OR error IS NOT NULL
        ORDER BY at DESC,request_id,source,url LIMIT :limit"""
        ),
        {"uid": uid, "day": False, "delivery": delivery, "errors": errors, "limit": limit},
    )
    return [
        Activity(
            r.at,
            r.uid,
            r.username,
            safe_code(r.source, "web"),
            r.action,
            r.result,
            public_source(r.url),
            r.files,
            int(r.size),
            safe_code(r.error),
        )
        for r in rows
    ]


async def commands(db: AsyncSession, uid: int | None, limit: int) -> list[Activity]:
    # Extract just the command verb in SQL. Never fetch search terms, invite codes or captions.
    rows = await db.execute(
        text(r"""
        SELECT u.received_at, t.telegram_user_id, t.username,
          lower(substring(ltrim(coalesce(u.raw_payload #>> '{message,text}',
             u.raw_payload #>> '{message,caption}')) FROM '^(/[A-Za-z][A-Za-z0-9_]{0,31})(?:@|\s|$)')) AS verb
        FROM telegram.updates u JOIN core.telegram_identities t
          ON t.telegram_user_id::text=u.raw_payload #>> '{message,from,id}'
        WHERE u.status='processed' AND (CAST(:uid AS bigint) IS NULL OR t.telegram_user_id=:uid)
          AND coalesce(u.raw_payload #>> '{message,chat,type}','')='private'
          AND ltrim(coalesce(u.raw_payload #>> '{message,text}',u.raw_payload #>> '{message,caption}')) LIKE '/%'
          AND NOT EXISTS(SELECT 1 FROM downloads.requests r WHERE r.telegram_update_id=u.update_id)
          AND ltrim(coalesce(u.raw_payload #>> '{message,text}',u.raw_payload #>> '{message,caption}'))
              !~* '^/(logs|stats|errors|user)(@|\s|$)'
        ORDER BY u.received_at DESC LIMIT :limit
    """),
        {"uid": uid, "limit": limit},
    )
    return [
        Activity(r.received_at, r.telegram_user_id, r.username, "Telegram", r.verb, "получено")
        for r in rows
        if r.verb
    ]


# Other final operations without a download link. Reports must not double count
# failed acquisition jobs already represented by their parent download.
async def operations(
    db: AsyncSession, uid: int | None, limit: int, *, errors: bool = False, job: UUID | None = None
) -> list[Activity]:
    rows = await db.execute(
        text("""
        SELECT j.finished_at, t.telegram_user_id AS uid, t.username, j.type,
            CASE WHEN d.target_kind='mirror' THEN 'зеркало'
                 WHEN d.kind='video_note' THEN 'кружок'
                 WHEN j.type='audio_send' THEN 'аудио'
                 WHEN j.payload ? 'song_update' OR j.payload ? 'library_track' THEN '/song'
                 ELSE j.type END AS action,
            CASE WHEN j.status='failed' THEN coalesce(j.last_error_code,'job_failed')
                 ELSE j.result->>'activity_error' END AS error,
            j.result->>'size_bytes' AS size, j.result->>'files' AS files,
            coalesce(j.result->>'public_url', (
                SELECT CASE WHEN count(*)=1 THEN max(coalesce(i.normalized_url,i.original_url)) END
                FROM downloads.requests r JOIN downloads.request_items i ON i.request_id=r.id
                WHERE r.user_id=j.owner_user_id AND r.id=coalesce(j.request_id,
                          CAST(j.payload->>'source_request_id' AS uuid))
                  AND (r.item_count=1 OR EXISTS (
                      SELECT 1 FROM media.origins o JOIN media.assets a ON a.media_item_id=o.media_item_id
                      WHERE o.request_item_id=i.id AND a.id::text=j.payload->>'asset_id'))
            )) AS url
        FROM jobs.jobs j LEFT JOIN core.telegram_identities t ON t.user_id=j.owner_user_id
        LEFT JOIN delivery.deliveries d ON d.job_id=j.id
        WHERE (CAST(:job AS uuid) IS NULL OR j.id=:job)
          AND (CAST(:uid AS bigint) IS NULL OR t.telegram_user_id=:uid)
          AND j.finished_at IS NOT NULL
          AND (j.status='failed' OR (j.status='succeeded' AND (
              j.result ? 'activity_error' OR (NOT :errors AND (j.type='audio_send' OR
              (d.status='sent' AND (d.target_kind='mirror' OR d.kind='video_note'
                 OR j.payload ? 'song_update' OR j.payload ? 'library_track')))))))
          AND d.download_request_id IS NULL
          AND (j.request_item_id IS NULL OR j.type NOT IN ('download','asset_acquisition'))
        ORDER BY j.finished_at DESC LIMIT :limit
    """),
        {"uid": uid, "limit": limit, "errors": errors, "job": job},
    )
    return [
        Activity(
            r.finished_at,
            r.uid,
            r.username,
            "Telegram",
            r.action,
            "ошибка" if r.error else "отправлено",
            url=public_source(r.url),
            files=int(r.files or 0),
            size=int(r.size) if r.size is not None else None,
            error=safe_code(r.error),
        )
        for r in rows
    ]
