"""Private song search and replay of the requester's own linked recording."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.delivery.service import DeliveryService
from mybots.jobs.service import JobService
from mybots.sources.bookmarks import track_link
from mybots.sources.songs import song_query
from mybots.workspace.requests import Target


def own_audio(raw: dict[str, Any], owner: int) -> str | None:
    for msg in (raw, raw.get("reply_to_message") or {}):
        if (
            msg.get("from", {}).get("id") == owner
            and msg.get("chat", {}).get("id") == owner
            and not msg.get("has_protected_content")
            and not msg.get("forward_origin")
        ):
            audio: dict[str, Any] = msg.get("audio") or {}
            file_id = audio.get("file_id")
            if isinstance(file_id, str) and file_id:
                return file_id
    return None


async def library_song(
    db: AsyncSession,
    service: DeliveryService,
    jobs: JobService,
    uid: UUID,
    target: Target,
    query: str,
    key: str,
) -> bool:
    rows = await db.execute(
        text("""
        SELECT f.asset_id, f.title, f.author_name, f.original_name, m.canonical_url
        FROM gallery.library f JOIN media.media_items m ON m.id=f.media_item_id
        WHERE f.user_id=:uid AND f.origin='import' AND f.media_kind='audio'
          AND NOT f.is_private AND f.deleted_at IS NULL AND m.metadata ? 'library_track'
        ORDER BY f.saved_at DESC LIMIT 1000
    """),
        {"uid": uid},
    )
    wanted = set(query.split())
    for row in rows:
        names = (f"{row.title} {row.author_name or ''}", row.original_name or "")
        if not any(
            set(song_query(re.sub(r"\.\w{2,5}$", "", name.strip())).split()) == wanted
            for name in names
        ):
            continue
        link = track_link(row.canonical_url or "")
        if not link:
            continue
        intent = await service.repository.create_intent(
            db,
            user_id=uid,
            chat_id=target.chat_id,
            telegram_chat_id=target.telegram_id,
            reply_to_message_id=target.reply_id,
            message_thread_id=target.thread_id,
            idempotency_key=key,
        )
        if not intent.job_id:
            await service.enqueue_assets(
                db,
                jobs,
                delivery_id=intent.id,
                user_id=uid,
                items=[(row.asset_id, 1, link.caption())],
                first_kind="audio",
                request_id=None,
                library_track=True,
            )
        return True
    return False
