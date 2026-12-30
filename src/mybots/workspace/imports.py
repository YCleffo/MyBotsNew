"""Only update IDs enter the queue. Resolve the attachment again under its owner's ID."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, cast

from sqlalchemy.ext.asyncio import AsyncSession

from mybots.db.models.telegram import TelegramUpdateRow
from mybots.downloads.url_extractor import extract_urls
from mybots.jobs.models import JobResourceClass
from mybots.jobs.service import JobService
from mybots.sources.bookmarks import TrackLink, track_link
from mybots.telegram.models import parse_update
from mybots.workspace.access import Actor
from mybots.workspace.contracts import Problem
from mybots.workspace.requests import Target

_EXT = {
    "photo": ".jpg",
    "video": ".mp4",
    "video_note": ".mp4",
    "animation": ".mp4",
    "audio": ".mp3",
    "voice": ".ogg",
    "document": ".bin",
}


@dataclass(frozen=True, slots=True)
class Attachment:
    name: str
    file_id: str
    size: int
    video: bool
    track: TrackLink | None = None


def attached_track(raw: dict[str, Any], sender: int) -> TrackLink | None:
    if raw.get("has_protected_content") or not (raw.get("audio") or raw.get("document")):
        return None
    caption = raw.get("caption") or ""
    if not caption:
        reply: dict[str, Any] = raw.get("reply_to_message") or {}
        author: dict[str, Any] = reply.get("from") or {}
        if author.get("id") != sender:
            return None
        caption = reply.get("text") or ""
    if not isinstance(caption, str):
        return None
    urls = extract_urls(caption, 2)
    return track_link(urls[0]) if len(urls) == 1 and caption.strip() == urls[0] else None


def attachment(raw: dict[str, Any]) -> Attachment:
    for item in (raw, raw.get("reply_to_message") or {}):
        if item.get("has_protected_content"):
            continue
        for kind, extension in _EXT.items():
            value = item.get(kind)
            if kind == "photo" and isinstance(value, list) and value:
                value = cast(list[object], value)[-1]
            if not isinstance(value, dict):
                continue
            file = cast(dict[str, Any], value)
            if not file.get("file_id"):
                continue
            video = kind in ("video", "video_note", "animation") or str(
                file.get("mime_type", "")
            ).startswith("video/")
            return Attachment(
                name=str(file.get("file_name") or f"{kind}-{item.get('message_id')}{extension}")[
                    :220
                ],
                file_id=str(file["file_id"]),
                size=int(file.get("file_size") or 0),
                video=video,
            )
    raise Problem("Добавьте файл к команде или ответьте ею на сообщение с вложением.")


async def queue_import(
    db: AsyncSession,
    jobs: JobService,
    actor: Actor,
    target: Target,
    raw: dict[str, Any],
    *,
    remux: bool = False,
) -> str:
    actor.check()
    if target.telegram_id != actor.telegram_id or target.update_id is None:
        raise Problem("Вложения можно добавить только из личного чата.")
    file = attachment(raw)
    if remux and not file.video:
        raise Problem("Для /remux нужен видеофайл.")
    await jobs.enqueue(
        db,
        "telegram_import",
        JobResourceClass.IO,
        f"import:{target.update_id}",
        {"update_id": target.update_id, "remux": remux},
        owner_user_id=actor.id,
        max_attempts=3,
        timeout_seconds=1200,
        concurrency_key=f"import:{actor.id}",
    )
    return "Готовлю MP4. Результат придёт в чат." if remux else "Добавляю файл в /gallery."


async def resolve_attachment(db: AsyncSession, actor: Actor, update_id: int) -> Attachment:
    row = await db.get(TelegramUpdateRow, update_id)
    if row and row.chat_id == actor.telegram_id:
        message = parse_update(row.raw_payload).message
        if (
            message
            and message.chat.type == "private"
            and message.from_user
            and message.from_user.id == actor.telegram_id
        ):
            raw = message.raw or {}
            return replace(attachment(raw), track=attached_track(raw, actor.telegram_id))
    raise Problem("Нет доступа к этому вложению.", 403)
