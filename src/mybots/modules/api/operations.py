from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Query

from mybots.modules.api.dependencies import App, Db, User
from mybots.telegram.channels import change_channel, list_channels
from mybots.workspace import contracts as c
from mybots.workspace import requests, workers

api = APIRouter()


@api.get("/sources")
async def sources(db: Db, ws: App, actor: User) -> list[c.Destination]:
    return await ws.ops.destinations(db)


@api.get("/channels")
async def channels(db: Db, actor: User) -> list[c.Channel]:
    return await list_channels(db, actor.id)


@api.post("/channels")
async def channel(db: Db, actor: User, ws: App, item: c.ChannelAction) -> c.Result:
    message = await change_channel(db, ws.gateway, actor.id, actor.telegram_id, item)
    return c.Result(message=message)


@api.post("/search")
async def search(ws: App, actor: User, item: c.Search) -> list[c.SearchResult]:
    return await requests.search(ws.http, item.text)


@api.post("/submit")
async def submit(db: Db, ws: App, actor: User, item: c.Submit) -> c.Enqueued:
    return await ws.ops.submit(db, actor, item)


@api.post("/send")
async def send(db: Db, ws: App, actor: User, item: c.SendFiles) -> c.Enqueued:
    return await ws.ops.send(db, actor, item)


@api.get("/queue")
async def queue(db: Db, actor: User, offset: int = Query(0, ge=0), active: bool = False) -> c.Queue:
    return await requests.history(db, actor, offset, active=active)


@api.post("/queue/{key}/retry")
async def retry(db: Db, ws: App, actor: User, key: UUID, action: c.Key) -> c.Enqueued:
    return await ws.ops.retry(db, actor, key, action.key)


@api.delete("/queue/{key}")
async def cancel(db: Db, ws: App, actor: User, key: UUID) -> c.Result:
    return await ws.ops.cancel(db, actor, key)


@api.delete("/edits/{key}")
async def cancel_edit(db: Db, ws: App, actor: User, key: UUID) -> c.Result:
    return await workers.cancel_edit(db, ws, actor, key)
