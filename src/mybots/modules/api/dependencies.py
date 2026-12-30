"""Authentication and transaction dependencies. Never trust a user ID supplied by a client."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, cast
from uuid import UUID

from fastapi import Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.workspace.access import Actor, actor_for
from mybots.workspace.runtime import Workspace

SESSION = "__Host-mybots"


def share_cookie(key: UUID) -> str:
    return f"__Host-gallery-{key.hex}"


def cookie(response: Response, name: str, value: str, ttl: int) -> None:
    response.set_cookie(
        name, value, max_age=ttl, path="/", secure=True, httponly=True, samesite="none"
    )
    # Starlette's native partitioned flag is only available with Python 3.14.
    response.headers["set-cookie"] += "; Partitioned"


def workspace(request: Request) -> Workspace:
    return cast(Workspace, request.app.state.workspace)


App = Annotated[Workspace, Depends(workspace)]


async def transaction(ws: App) -> AsyncIterator[AsyncSession]:
    async with ws.sessions.begin() as db:
        yield db


Db = Annotated[AsyncSession, Depends(transaction, scope="function")]


async def viewer(request: Request, ws: App, db: Db) -> Actor:
    session, user = await ws.auth.authenticate_token(db, request.cookies.get(SESSION, ""))
    return await actor_for(db, user.id, ws.ops.settings.telegram.owner_id, session.id)


Viewer = Annotated[Actor, Depends(viewer)]


async def available(actor: Viewer) -> Actor:
    actor.check()
    return actor


User = Annotated[Actor, Depends(available)]
