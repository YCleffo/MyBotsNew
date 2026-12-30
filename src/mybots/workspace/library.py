"""Single ownership and visibility boundary for all library views, media and exports."""

from __future__ import annotations

import json
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.workspace.access import Actor, user_lock
from mybots.workspace.contracts import (
    Bookmark,
    File,
    FilePage,
    FileUpdate,
    Filter,
    ListKind,
    PlayPosition,
    Problem,
    Result,
    SavedQuery,
    SaveQuery,
    Usage,
)

_FIELDS = """
    f.asset_id AS id,f.media_kind AS kind,left(f.title,500) AS title,f.source_key AS source,
    f.source_title,f.mime_type AS mime,coalesce(f.size_bytes,0) AS size,f.width,f.height,
    f.duration_ms AS duration,(f.audio_codec IS NOT NULL OR f.media_kind='audio') AS audio,
    left(f.author_name,250) AS author,f.saved_at AS created_at,f.album_id AS album,f.position,
    f.folder_id AS folder,f.is_favorite AS favorite,f.tags,f.is_private AS private,
    (f.deleted_at IS NOT NULL) AS trashed,f.resume_ms AS resume,
    coalesce(f.original_name,f.filename) AS filename,left(f.description,4096) AS description,
    CASE WHEN f.canonical_url ~ '^https?://' AND f.source_key<>'generic_web'
         THEN split_part(f.canonical_url,'#',1) END AS url
"""


async def linked_recording(db: AsyncSession, uid: UUID, key: str) -> UUID | None:
    return await db.scalar(
        text("""SELECT f.asset_id FROM gallery.library f
            JOIN media.media_items m ON m.id=f.media_item_id
            WHERE f.user_id=:uid AND f.origin='import' AND f.media_kind='audio'
              AND NOT f.is_private AND f.deleted_at IS NULL
              AND m.metadata->>'library_track'=:key
            ORDER BY m.created_at DESC, f.asset_id LIMIT 1"""),
        {"uid": uid, "key": key},
    )


async def index_delivery(db: AsyncSession, delivery_id: UUID) -> None:
    await db.execute(
        text("""
        INSERT INTO gallery.entries(id,user_id,media_item_id,asset_id,album_id,position,saved_at)
        SELECT gen_random_uuid(),user_id,media_item_id,asset_id,album_id,position,saved_at
        FROM (SELECT DISTINCT ON (user_id,asset_id) * FROM gallery.receipts
              WHERE album_id=:delivery ORDER BY user_id,asset_id,position) receipts
        ON CONFLICT(user_id,asset_id) DO UPDATE SET saved_at=excluded.saved_at,
            album_id=excluded.album_id,position=excluded.position
        WHERE NOT gallery.entries.is_private AND gallery.entries.deleted_at IS NULL
    """),
        {"delivery": delivery_id},
    )


async def require_list(db: AsyncSession, uid: UUID, lid: UUID | None, kind: ListKind) -> None:
    if lid is None:
        return
    if not await db.scalar(
        text("SELECT 1 FROM gallery.lists WHERE id=:lid AND user_id=:uid AND kind=:kind"),
        {"lid": lid, "uid": uid, "kind": kind},
    ):
        raise Problem("Папка или плейлист недоступны.", 404)


async def browse(
    db: AsyncSession, actor: Actor, query: Filter, *, short_id: str | None = None
) -> FilePage:
    actor.check()
    if query.view == "safe":
        actor.open_safe()
    params: dict[str, object] = {"uid": actor.id, "limit": query.limit, "offset": query.offset}
    terms = [
        "f.user_id=:uid",
        "f.is_private" if query.view == "safe" else "NOT f.is_private",
        "f.deleted_at IS NOT NULL" if query.view == "trash" else "f.deleted_at IS NULL",
    ]
    join = ""
    order = {
        "new": "f.saved_at DESC,f.position",
        "old": "f.saved_at,f.position",
        "name": "lower(f.title)",
        "size": "f.size_bytes DESC NULLS LAST",
        "played": "f.last_played_at DESC NULLS LAST",
    }[query.sort]
    if query.q:
        terms.append("""strpos(lower(concat_ws(' ',f.title,f.author_name,f.description,f.source_key,
            f.source_title,f.filename,f.original_name,f.media_kind,CAST(f.tags AS text))),lower(:q))>0""")
        params["q"] = query.q
    if short_id:
        terms.append("right(CAST(f.asset_id AS text),12)=lower(:short)")
        params["short"] = short_id
    if query.favorite:
        terms.append("f.is_favorite")
    for name, column in (("kind", "media_kind"), ("source", "source_key"), ("album", "album_id")):
        value = getattr(query, name)
        if value:
            params[name] = value
            terms.append(f"f.{column}=:{name}")
    if query.view == "folder" or query.folder:
        params["folder"] = query.folder
        terms.append("f.folder_id IS NOT DISTINCT FROM CAST(:folder AS uuid)")
    if query.album:
        order = "f.position"
    if query.view == "played":
        terms.append("f.last_played_at IS NOT NULL")
        order = "f.last_played_at DESC"
    if query.view == "albums":
        terms.append("""f.album_id IN (SELECT album_id FROM gallery.entries e WHERE e.user_id=:uid
            AND NOT is_private AND deleted_at IS NULL GROUP BY album_id HAVING count(*)>1)""")
        order = "f.album_id,f.position"
    if query.view == "duplicates":
        terms.append("""f.sha256 IN (SELECT sha256 FROM gallery.library WHERE user_id=:uid
            AND NOT is_private AND deleted_at IS NULL GROUP BY sha256 HAVING count(*)>1)""")
        order = "f.sha256,f.saved_at"
    if query.playlist:
        join = "JOIN gallery.playlist_items p ON p.user_id=f.user_id AND p.asset_id=f.asset_id AND p.list_id=:playlist"
        params["playlist"] = query.playlist
        order = "p.position"
    # SQL fragments are chosen solely from the constants above. User data always stays bound.
    sql = f"""SELECT {_FIELDS},count(*) OVER() AS total,sum(f.size_bytes) OVER() AS bytes
        FROM gallery.library f {join} WHERE {" AND ".join(terms)}
        ORDER BY {order},f.asset_id DESC LIMIT :limit OFFSET :offset"""
    rows = (await db.execute(text(sql), params)).mappings().all()
    total = int(rows[0]["total"]) if rows else 0
    files = [File.model_validate({k: r[k] for k in File.model_fields}) for r in rows]
    return FilePage(
        items=files,
        total=total,
        size=int(rows[0]["bytes"] or 0) if rows else 0,
        more=query.offset + len(files) < total,
    )


async def selected(
    db: AsyncSession, actor: Actor, ids: list[UUID], *, safe: bool = False, trash: bool = False
) -> list[File]:
    actor.check()
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise Problem("Выберите файлы.")
    rows = (
        (
            await db.execute(
                text(f"""SELECT {_FIELDS} FROM gallery.library f
        WHERE f.user_id=:uid AND f.asset_id=ANY(CAST(:ids AS uuid[]))
        AND (:safe OR NOT f.is_private) AND (:trash OR f.deleted_at IS NULL)
        ORDER BY array_position(CAST(:ids AS uuid[]),f.asset_id)
    """),
                {"uid": actor.id, "ids": ids, "safe": safe and actor.unlocked, "trash": trash},
            )
        )
        .mappings()
        .all()
    )
    if len(rows) != len(ids):
        raise Problem("Один или несколько файлов недоступны.", 404, "missing_file")
    return [File.model_validate(r) for r in rows]


async def invalidate_shares(db: AsyncSession, uid: UUID, ids: list[UUID]) -> None:
    # Never silently expose the same file again if it is later restored.
    await db.execute(
        text("""
        UPDATE gallery.shares SET disabled_at=now(),revision=revision+1
        WHERE user_id=:uid AND disabled_at IS NULL AND id IN
        (SELECT share_id FROM gallery.share_items WHERE user_id=:uid AND asset_id=ANY(CAST(:ids AS uuid[])))
    """),
        {"uid": uid, "ids": ids},
    )


async def change_files(db: AsyncSession, actor: Actor, change: FileUpdate) -> Result:
    await user_lock(db, actor.id)
    op = change.op
    trash = op in ("restore", "forget")
    files = await selected(
        db, actor, change.ids, safe=op in ("rename", "tags", "reveal"), trash=trash
    )
    if any(f.trashed != trash for f in files):
        raise Problem("Файлы уже перемещены. Обновите список.", 409)
    ids = [f.id for f in files]
    values: dict[str, object] = {"uid": actor.id, "ids": ids}
    clause = " WHERE user_id=:uid AND asset_id=ANY(CAST(:ids AS uuid[]))"
    if op == "move":
        await require_list(db, actor.id, change.folder, "folder")
        values["folder"] = change.folder
    if op == "rename":
        if len(files) != 1 or not change.title:
            raise Problem("Укажите новое название одного файла.")
        values["title"] = change.title
    if op == "tags":
        values["tags"] = json.dumps(list(dict.fromkeys(change.tags)))
    if op in ("hide", "reveal"):
        actor.open_safe()
    if op in ("hide", "trash", "forget"):
        await invalidate_shares(db, actor.id, ids)
        await db.execute(
            text("""UPDATE gallery.lists SET cover_id=NULL,updated_at=now()
            WHERE user_id=:uid AND cover_id=ANY(CAST(:ids AS uuid[]))"""),
            values,
        )
    if op == "hide":
        await db.execute(text("DELETE FROM gallery.playlist_items" + clause), values)
    if op == "forget":
        await db.execute(text("DELETE FROM gallery.entries" + clause), values)
        return Result(message="Удалено из медиатеки")
    update = {
        "favorite": "is_favorite=true",
        "unfavorite": "is_favorite=false",
        "tags": "tags=CAST(:tags AS jsonb)",
        "rename": "title_override=:title",
        "trash": "deleted_at=now()",
        "restore": "deleted_at=NULL",
        "hide": "is_private=true,folder_id=NULL",
        "reveal": "is_private=false",
        "move": "folder_id=:folder",
    }[op]
    await db.execute(text("UPDATE gallery.entries SET " + update + clause), values)
    return Result(
        message={
            "hide": "Перемещено в сейф",
            "reveal": "Возвращено в медиатеку",
            "move": "Файлы перемещены",
            "favorite": "Добавлено в избранное",
            "unfavorite": "Убрано из избранного",
            "rename": "Название обновлено",
            "trash": "Перемещено в корзину",
            "restore": "Восстановлено",
            "tags": "Теги обновлены",
        }[op]
    )


async def record_position(
    db: AsyncSession, actor: Actor, file_id: UUID, position: PlayPosition
) -> Result:
    await db.execute(
        text("""UPDATE gallery.entries SET resume_ms=:ms,last_played_at=now()
      WHERE asset_id=:file AND user_id=:uid AND NOT is_private AND deleted_at IS NULL"""),
        {"uid": actor.id, "ms": position.milliseconds, "file": file_id},
    )
    return Result(message="Сохранено")


async def usage(db: AsyncSession, actor: Actor) -> Usage:
    rows = (
        await db.execute(
            text("""
        SELECT media_kind,source_title,count(*) AS n,coalesce(sum(size_bytes),0) AS size,
        count(*) FILTER(WHERE is_favorite) AS stars FROM gallery.library
        WHERE user_id=:uid AND NOT is_private AND deleted_at IS NULL GROUP BY media_kind,source_title
        ORDER BY n DESC
    """),
            {"uid": actor.id},
        )
    ).all()
    rest = (
        await db.execute(
            text("""
        SELECT (SELECT count(*) FROM downloads.requests WHERE user_id=:uid) AS downloads,
            count(*) FILTER(WHERE deleted_at IS NOT NULL) AS trash,
            count(sha256) FILTER(WHERE deleted_at IS NULL)-count(DISTINCT sha256) FILTER(WHERE deleted_at IS NULL) AS dup
        FROM gallery.library WHERE user_id=:uid AND NOT is_private
    """),
            {"uid": actor.id},
        )
    ).one()
    result = Usage(
        count=0,
        bytes=0,
        favorite=0,
        trash=rest.trash,
        downloads=rest.downloads,
        duplicates=rest.dup,
        kinds={},
        sizes={},
        sources={},
    )
    for kind, source, n, size, stars in rows:
        result.count += n
        result.bytes += int(size)
        result.favorite += stars
        result.kinds[kind] = result.kinds.get(kind, 0) + n
        result.sizes[kind] = result.sizes.get(kind, 0) + int(size)
        result.sources[source] = result.sources.get(source, 0) + n
    return result


async def queries(db: AsyncSession, actor: Actor) -> list[SavedQuery]:
    rows = (
        await db.execute(
            text("""SELECT id,name,kind,filters FROM gallery.queries
        WHERE user_id=:uid ORDER BY updated_at DESC LIMIT 70"""),
            {"uid": actor.id},
        )
    ).mappings()
    return [SavedQuery.model_validate(r) for r in rows]


async def save_query(db: AsyncSession, actor: Actor, item: SaveQuery) -> Result:
    if item.filters.view == "safe":
        raise Problem("Запросы в сейфе не сохраняются.")
    await db.execute(
        text("""INSERT INTO gallery.queries(id,user_id,kind,name,filters)
        VALUES(gen_random_uuid(),:uid,:kind,:name,CAST(:filters AS jsonb))
        ON CONFLICT(user_id,kind,name) DO UPDATE SET updated_at=now(),filters=excluded.filters"""),
        {
            "uid": actor.id,
            "name": item.name,
            "kind": item.kind,
            "filters": item.filters.model_dump_json(exclude={"offset"}),
        },
    )
    await db.execute(
        text("""DELETE FROM gallery.queries WHERE id IN (SELECT id FROM gallery.queries
        WHERE user_id=:uid AND kind=:kind ORDER BY updated_at DESC OFFSET :keep)"""),
        {"uid": actor.id, "kind": item.kind, "keep": 20 if item.kind == "recent" else 50},
    )
    return Result(message="Поиск сохранён")


async def bookmarks(db: AsyncSession, actor: Actor) -> list[Bookmark]:
    rows = (
        await db.execute(
            text("""SELECT id,title,url,source_key AS source,saved_at AS created_at
        FROM gallery.bookmarks WHERE user_id=:uid ORDER BY saved_at DESC LIMIT 500"""),
            {"uid": actor.id},
        )
    ).mappings()
    return [Bookmark.model_validate(r) for r in rows]


async def remove_record(
    db: AsyncSession, actor: Actor, key: UUID, *, bookmark: bool = False
) -> Result:
    table = "bookmarks" if bookmark else "queries"
    await db.execute(
        text(f"DELETE FROM gallery.{table} WHERE user_id=:uid AND id=:key"),
        {"uid": actor.id, "key": key},
    )
    return Result(message="Удалено")
