"""Folder and playlist operations. The owner lock serializes moves and reordering."""

from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.workspace.access import Actor, user_lock
from mybots.workspace.contracts import ChangeList, CreateList, ListItem, Problem, Result
from mybots.workspace.library import require_list, selected


async def lists(db: AsyncSession, actor: Actor, lid: UUID | None = None) -> list[ListItem]:
    rows = (
        await db.execute(
            text("""
        WITH contents AS (
            SELECT folder_id AS lid,asset_id,size_bytes FROM gallery.library
            WHERE user_id=:uid AND NOT is_private AND deleted_at IS NULL AND folder_id IS NOT NULL
            UNION ALL
            SELECT p.list_id,f.asset_id,f.size_bytes FROM gallery.playlist_items p
            JOIN gallery.library f ON f.user_id=p.user_id AND f.asset_id=p.asset_id
            WHERE p.user_id=:uid AND NOT f.is_private AND f.deleted_at IS NULL
        )
        SELECT l.id,l.title,l.kind,l.description,l.parent_id AS parent,
          CASE WHEN cover.asset_id IS NOT NULL THEN l.cover_id END AS cover,
          l.updated_at,count(c.asset_id) AS count,coalesce(sum(c.size_bytes),0) AS size
        FROM gallery.lists l LEFT JOIN contents c ON c.lid=l.id
        LEFT JOIN gallery.library cover ON cover.asset_id=l.cover_id AND cover.user_id=l.user_id
           AND cover.deleted_at IS NULL AND NOT cover.is_private
        WHERE l.user_id=:uid AND (CAST(:lid AS uuid) IS NULL OR l.id=:lid)
        GROUP BY l.id,cover.asset_id ORDER BY l.updated_at DESC,l.id
    """),
            {"uid": actor.id, "lid": lid},
        )
    ).mappings()
    return [ListItem.model_validate(r) for r in rows]


async def create(db: AsyncSession, actor: Actor, item: CreateList) -> ListItem:
    await user_lock(db, actor.id)
    if item.kind == "playlist" and item.parent:
        raise Problem("Плейлисты хранятся отдельно.")
    await require_list(db, actor.id, item.parent, "folder")
    if (
        int(
            await db.scalar(
                text("SELECT count(*) FROM gallery.lists WHERE user_id=:uid"), {"uid": actor.id}
            )
            or 0
        )
        >= 1000
    ):
        raise Problem("Достигнут лимит в 1000 папок и плейлистов.")
    lid = uuid4()
    await db.execute(
        text("""
        INSERT INTO gallery.lists(id,user_id,kind,title,parent_id,description)
        VALUES(:lid,:uid,:kind,:title,:parent,:description)
    """),
        {
            "lid": lid,
            "uid": actor.id,
            "kind": item.kind,
            "title": item.title,
            "parent": item.parent,
            "description": item.description,
        },
    )
    if item.ids:
        return await change(db, actor, lid, ChangeList(op="add", ids=item.ids))
    return (await lists(db, actor, lid))[0]


async def change(db: AsyncSession, actor: Actor, lid: UUID, change: ChangeList) -> ListItem:
    await user_lock(db, actor.id)
    loaded = await lists(db, actor, lid)
    if not loaded:
        raise Problem("Подборка недоступна.", 404)
    op = change.op
    folder = loaded[0].kind == "folder"
    args: dict[str, object] = {"lid": lid, "uid": actor.id}
    update = "updated_at=now()"
    if op == "move":
        if not folder:
            raise Problem("Перемещать можно только папки.")
        await require_list(db, actor.id, change.parent, "folder")
        args["parent"] = change.parent
        if change.parent and await db.scalar(
            text("""
            WITH RECURSIVE ancestors(id,parent_id) AS (
                SELECT id,parent_id FROM gallery.lists WHERE user_id=:uid AND id=:parent
                UNION SELECT l.id,l.parent_id FROM gallery.lists l JOIN ancestors a ON a.parent_id=l.id
                WHERE l.user_id=:uid)
            SELECT true FROM ancestors WHERE id=:lid
        """),
            args,
        ):
            raise Problem("Нельзя вложить папку в саму себя или её подпапку.")
        update += ",parent_id=:parent"
    elif op == "rename":
        if not change.title:
            raise Problem("Укажите название.")
        update += ",title=:title"
        args["title"] = change.title
    elif op == "describe":
        update += ",description=:description"
        args["description"] = change.description
    elif op == "cover":
        if change.cover:
            if (await selected(db, actor, [change.cover]))[0].kind not in (
                "video",
                "image",
                "animation",
            ):
                raise Problem("Для обложки выберите изображение или кадр видео.")
        update += ",cover_id=:cover"
        args["cover"] = change.cover
    elif op in ("add", "remove", "reorder"):
        files = await selected(db, actor, change.ids)
        ids = [f.id for f in files]
        args["ids"] = ids
        if folder:
            if op == "reorder":
                raise Problem("Ручной порядок доступен в плейлистах.")
            await db.execute(
                text("""UPDATE gallery.entries SET folder_id=CASE WHEN :adding THEN CAST(:lid AS uuid) END
                WHERE user_id=:uid AND asset_id=ANY(CAST(:ids AS uuid[])) AND (:adding OR folder_id=:lid)"""),
                {**args, "adding": op == "add"},
            )
        elif op == "remove":
            await db.execute(
                text("""DELETE FROM gallery.playlist_items WHERE list_id=:lid AND user_id=:uid
                AND asset_id=ANY(CAST(:ids AS uuid[]))"""),
                args,
            )
        elif op == "add":
            if any(f.kind not in ("video", "audio") for f in files):
                raise Problem("В плейлист можно добавлять аудио и видео.")
            if loaded[0].count + len(ids) > 1000:
                raise Problem("В одном плейлисте до 1000 треков.")
            await db.execute(
                text("""
               INSERT INTO gallery.playlist_items(user_id,list_id,asset_id,position)
               SELECT :uid,:lid,asset,idx+coalesce((SELECT max(position) FROM gallery.playlist_items WHERE list_id=:lid),0)
               FROM unnest(CAST(:ids AS uuid[])) WITH ORDINALITY AS track(asset,idx)
               ON CONFLICT DO NOTHING
            """),
                args,
            )
        else:
            changed = (
                await db.execute(
                    text("""
                UPDATE gallery.playlist_items p SET position=track.idx
                FROM unnest(CAST(:ids AS uuid[])) WITH ORDINALITY AS track(asset,idx)
                WHERE user_id=:uid AND list_id=:lid AND p.asset_id=track.asset RETURNING p.asset_id
            """),
                    args,
                )
            ).all()
            if len(changed) != loaded[0].count or len(ids) != len(changed):
                raise Problem("Состав плейлиста изменился. Обновите список.", 409)
    await db.execute(
        text("UPDATE gallery.lists SET " + update + " WHERE user_id=:uid AND id=:lid"), args
    )
    return (await lists(db, actor, lid))[0]


async def remove(db: AsyncSession, actor: Actor, lid: UUID) -> Result:
    await user_lock(db, actor.id)
    loaded = await lists(db, actor, lid)
    if not loaded:
        raise Problem("Подборка недоступна.", 404)
    args = {"uid": actor.id, "lid": lid, "parent": loaded[0].parent}
    for table, field in (
        ("entries", "folder_id"),
        ("uploads", "folder_id"),
        ("lists", "parent_id"),
    ):
        await db.execute(
            text(f"""UPDATE gallery.{table} SET {field}=:parent
            WHERE {field}=:lid AND user_id=:uid"""),
            args,
        )
    await db.execute(text("DELETE FROM gallery.lists WHERE user_id=:uid AND id=:lid"), args)
    return Result(message="Удалено. Файлы сохранены")
