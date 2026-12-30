from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse

from mybots.modules.api import media
from mybots.modules.api.dependencies import App, Db, User, cookie, share_cookie
from mybots.workspace import assets, library, lists, workers
from mybots.workspace import contracts as c
from mybots.workspace.shares import GRANT_TTL

api = APIRouter()


@api.post("/library")
async def browse(db: Db, actor: User, query: c.Filter) -> c.FilePage:
    return await library.browse(db, actor, query)


@api.get("/library/{asset}")
async def detail(db: Db, actor: User, asset: UUID) -> c.File:
    return (await library.selected(db, actor, [asset], safe=True, trash=True))[0]


@api.patch("/library")
async def modify(db: Db, actor: User, change: c.FileUpdate) -> c.Result:
    return await library.change_files(db, actor, change)


@api.post("/library/{asset}/position")
async def position(db: Db, actor: User, asset: UUID, value: c.PlayPosition) -> c.Result:
    return await library.record_position(db, actor, asset, value)


@api.post("/library/{asset}/render")
async def render(db: Db, ws: App, actor: User, asset: UUID, edit: c.Render) -> c.Enqueued:
    return await workers.enqueue_edit(db, ws, actor, asset, edit)


@api.get("/media/{asset}")
async def file(
    db: Db, ws: App, actor: User, asset: UUID, thumb: bool = False, download: bool = False
) -> FileResponse:
    return await media.stream(
        db,
        ws,
        actor.id,
        asset,
        thumbnail=thumb,
        download=download,
        private=actor.unlocked,
        trash=True,
    )


@api.post("/archive")
async def archive(db: Db, ws: App, actor: User, selection: c.Selection) -> StreamingResponse:
    return await media.archive(db, ws, actor, selection.ids)


@api.get("/usage")
async def usage(db: Db, actor: User) -> c.Usage:
    return await library.usage(db, actor)


@api.get("/collections")
async def collections(db: Db, actor: User) -> list[c.ListItem]:
    return await lists.lists(db, actor)


@api.post("/collections")
async def create(db: Db, actor: User, item: c.CreateList) -> c.ListItem:
    return await lists.create(db, actor, item)


@api.patch("/collections/{key}")
async def collection(db: Db, actor: User, key: UUID, change: c.ChangeList) -> c.ListItem:
    return await lists.change(db, actor, key, change)


@api.delete("/collections/{key}")
async def remove_collection(db: Db, actor: User, key: UUID) -> c.Result:
    return await lists.remove(db, actor, key)


@api.get("/queries")
async def queries(db: Db, actor: User) -> list[c.SavedQuery]:
    return await library.queries(db, actor)


@api.post("/queries")
async def save_query(db: Db, actor: User, item: c.SaveQuery) -> c.Result:
    return await library.save_query(db, actor, item)


@api.delete("/queries/{key}")
async def remove_query(db: Db, actor: User, key: UUID) -> c.Result:
    return await library.remove_record(db, actor, key)


@api.get("/bookmarks")
async def bookmarks(db: Db, actor: User) -> list[c.Bookmark]:
    return await library.bookmarks(db, actor)


@api.delete("/bookmarks/{key}")
async def remove_bookmark(db: Db, actor: User, key: UUID) -> c.Result:
    return await library.remove_record(db, actor, key, bookmark=True)


@api.post("/uploads")
async def upload(db: Db, ws: App, actor: User, item: c.UploadStart) -> c.Upload:
    return await assets.start_upload(db, ws, actor, item)


@api.get("/uploads/{key}")
async def upload_state(db: Db, actor: User, key: UUID) -> c.Upload:
    return await assets.upload_state(db, actor, key)


@api.put("/uploads/{key}")
async def chunk(
    db: Db,
    ws: App,
    actor: User,
    key: UUID,
    offset: Annotated[int, Query(ge=0)],
    data: Annotated[bytes, Body(media_type="application/octet-stream")],
) -> c.Upload:
    return await assets.append(db, ws, actor, key, offset, data)


@api.delete("/uploads/{key}")
async def discard(db: Db, ws: App, actor: User, key: UUID) -> c.Result:
    return await assets.discard(db, ws, actor, key)


@api.get("/shares")
async def shares(db: Db, ws: App, actor: User) -> list[c.Share]:
    return await ws.sharing.owned(db, actor, ws.base)


@api.post("/shares")
async def share(db: Db, ws: App, actor: User, settings: c.NewShare) -> c.Share:
    return await ws.sharing.save(db, actor, ws.base, settings)


@api.put("/shares/{key}")
async def update_share(
    db: Db, ws: App, actor: User, key: UUID, settings: c.ShareOptions
) -> c.Share:
    return await ws.sharing.save(db, actor, ws.base, settings, key)


@api.delete("/shares/{key}")
async def revoke(db: Db, ws: App, actor: User, key: UUID) -> c.Result:
    return await ws.sharing.revoke(db, actor, key)


@api.post("/public")
async def shared(
    db: Db, ws: App, access: c.ShareAccess, request: Request, response: Response
) -> c.PublicShare:
    name = share_cookie(ws.sharing.share_id(access))
    info, grant = await ws.sharing.open(db, access, request.cookies.get(name, ""))
    cookie(response, name, grant, GRANT_TTL)
    return info


@api.get("/public/{key}/{asset}")
async def shared_file(
    db: Db,
    ws: App,
    key: UUID,
    asset: UUID,
    request: Request,
    thumb: bool = False,
    download: bool = False,
) -> FileResponse:
    uid = await ws.sharing.authorize(
        db, request.cookies.get(share_cookie(key), ""), key, asset, download=download
    )
    return await media.stream(db, ws, uid, asset, thumbnail=thumb, download=download)
