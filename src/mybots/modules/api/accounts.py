from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Query, Request, Response

from mybots.modules.api.dependencies import SESSION, App, Db, User, Viewer, cookie
from mybots.workspace import access, admin, assets, identity
from mybots.workspace import contracts as c
from mybots.workspace.access import actor_for

api = APIRouter()


@api.get("/launch")
async def launch(ws: App) -> c.Launch:
    return c.Launch(bot=ws.bot, chunk_size=assets.CHUNK)


@api.post("/auth")
async def login(data: c.Login, db: Db, ws: App, response: Response) -> c.Viewer:
    if data.init_data:
        raw = data.init_data.get_secret_value()
        if len(raw.encode()) > ws.ops.settings.webapp.init_data_max_bytes:
            raise c.Problem("Слишком длинные данные запуска.", 413)
        auth = await ws.auth.authenticate_init_data(db, raw)
    elif data.ticket:
        uid = await identity.consume(db, "browser", data.ticket.get_secret_value())
        auth = await ws.auth.issue_for_browser(db, uid)
    else:
        raise c.Problem("Откройте приложение в Telegram.", 401)
    actor = await actor_for(db, auth.user.id, ws.ops.settings.telegram.owner_id, auth.session.id)
    if not auth.raw_session_token:
        raise c.Problem("Не удалось создать сессию.", 503)
    cookie(response, SESSION, auth.raw_session_token, ws.ops.settings.webapp.session_ttl_seconds)
    return actor.viewer(ws.ops.settings, ws.bot)


@api.get("/me")
async def me(ws: App, actor: Viewer) -> c.Viewer:
    return actor.viewer(ws.ops.settings, ws.bot)


@api.post("/logout")
async def logout(
    db: Db, ws: App, request: Request, response: Response, all_devices: bool = False
) -> c.Result:
    from mybots.auth.errors import AuthError

    try:
        session, user = await ws.auth.authenticate_token(db, request.cookies.get(SESSION, ""))
        if all_devices:
            await ws.auth.revoke_all_user_sessions(db, user.id)
        else:
            await ws.auth.revoke_session(db, session.id)
    except AuthError:
        pass
    cookie(response, SESSION, "", 0)
    return c.Result(message="Вы вышли из приложения")


@api.put("/preferences")
async def preferences(db: Db, actor: User, prefs: c.Preferences) -> c.Preferences:
    return await access.preferences(db, actor, prefs)


@api.post("/safe/pin")
async def pin(db: Db, actor: User, data: c.PinInput) -> c.Result:
    return await identity.setup(db, actor, data.pin)


@api.post("/safe/unlock")
async def unlock(db: Db, actor: User, data: c.PinInput) -> c.Result:
    return await identity.unlock(db, actor, data.pin)


@api.post("/safe/lock")
async def lock(db: Db, actor: User) -> c.Result:
    return await identity.lock(db, actor)


@api.post("/safe/recover")
async def recover(db: Db, actor: User, ws: App) -> c.Result:
    return await identity.recover(db, actor, ws.gateway, ws.secret)


@api.post("/safe/reset")
async def reset(db: Db, actor: User, ws: App, data: c.ResetPin) -> c.Result:
    return await identity.unlock(db, actor, data.pin, code=data.code, secret=ws.secret)


@api.get("/admin")
async def overview(db: Db, actor: User, ws: App) -> c.Overview:
    return await admin.overview(db, actor, ws.profiles)


@api.patch("/admin")
async def policy(db: Db, actor: User, change: c.ChangePolicy) -> c.Policy:
    return await admin.set_policy(db, actor, change)


@api.get("/admin/people")
async def people(
    db: Db,
    actor: User,
    ws: App,
    q: str = Query("", max_length=120),
    offset: int = Query(0, ge=0),
    pending: bool = False,
) -> c.People:
    return await admin.people(db, actor, ws.ops.settings.telegram.owner_id, q, offset, pending)


@api.post("/admin/people/{user_id}")
async def change_access(
    db: Db, actor: User, ws: App, user_id: UUID, change: c.AccessChange
) -> c.Result:
    ops = ws.ops
    return await admin.change_access(
        db, actor, ops.settings.telegram.owner_id, user_id, change, ops.downloads, ops.jobs
    )


@api.post("/admin/invite")
async def invite(db: Db, actor: User, ws: App) -> c.Link:
    return await identity.issue(db, actor, "invite", ws.bot)
