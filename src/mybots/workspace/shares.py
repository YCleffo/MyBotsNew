"""Explicit, revocable public collections. A link alone cannot stream a protected file."""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID, uuid4

from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.workspace.access import Actor, user_lock
from mybots.workspace.contracts import (
    NewShare,
    Problem,
    PublicFile,
    PublicShare,
    Result,
    Share,
    ShareAccess,
    ShareOptions,
)
from mybots.workspace.identity import hashed, matches
from mybots.workspace.library import selected

GRANT_TTL = 3600
_MISSING = "Ссылка отозвана или срок её действия истёк."


class Shares:
    def __init__(self, secret: str) -> None:
        self.links = URLSafeTimedSerializer(
            secret, salt="share-link-v1", signer_kwargs={"digest_method": sha256}
        )
        self.grants = URLSafeTimedSerializer(
            secret, salt="share-cookie-v1", signer_kwargs={"digest_method": sha256}
        )

    def _read(self, token: str, *, cookie: bool) -> tuple[UUID, int]:
        try:
            codec = self.grants if cookie else self.links
            key, revision = codec.loads(token, max_age=GRANT_TTL if cookie else None)
            return UUID(key), int(revision)
        except (BadData, ValueError, TypeError) as exc:
            raise Problem(_MISSING, 403 if cookie else 404, "share_expired") from exc

    async def owned(
        self, db: AsyncSession, actor: Actor, base: str, sid: UUID | None = None
    ) -> list[Share]:
        rows = (
            await db.execute(
                text(
                    """
            SELECT s.id,s.name,s.password_hash IS NOT NULL AS protected,s.expires_at,s.max_views,
                s.views,s.disabled_at IS NOT NULL AS disabled,s.allow_download,s.revision,
                (SELECT count(*) FROM gallery.share_items i WHERE i.share_id=s.id) AS count
            FROM gallery.shares s WHERE user_id=:uid AND (CAST(:sid AS uuid) IS NULL OR id=:sid)
            ORDER BY s.created_at DESC LIMIT 500
        """
                ),
                {"uid": actor.id, "sid": sid},
            )
        ).mappings()
        result: list[Share] = []
        for row in rows:
            item = dict(row)
            token = self.links.dumps([item["id"].hex, item.pop("revision")])
            url = f"{base}/#/share/{token}" if base and not item["disabled"] else ""
            result.append(Share.model_validate({**item, "url": url}))
        return result

    async def save(
        self,
        db: AsyncSession,
        actor: Actor,
        base: str,
        options: ShareOptions,
        sid: UUID | None = None,
    ) -> Share:
        if not base:
            raise Problem("Публичный адрес временно недоступен.", 503)
        await user_lock(db, actor.id)
        new = sid is None
        sid = sid or uuid4()
        params: dict[str, object] = {
            "sid": sid,
            "uid": actor.id,
            "name": options.name,
            "max": options.max_views,
            "hours": options.expires_hours,
            "download": options.allow_download,
            "password": await hashed(options.password.get_secret_value())
            if options.password
            else None,
        }
        if new and isinstance(options, NewShare):
            files = await selected(db, actor, options.ids)
            await db.execute(
                text("""
                INSERT INTO gallery.shares(id,user_id,name,password_hash,expires_at,max_views,allow_download)
                VALUES(:sid,:uid,:name,:password,now()+make_interval(hours=>:hours),:max,:download)
            """),
                params,
            )
            await db.execute(
                text("""
                INSERT INTO gallery.share_items(user_id,share_id,asset_id,position)
                SELECT :uid,:sid,asset,idx FROM unnest(CAST(:ids AS uuid[])) WITH ORDINALITY AS t(asset,idx)
            """),
                {**params, "ids": [f.id for f in files]},
            )
        else:
            # Preserve a password when only the expiry / counters change. Rotate the URL
            # and invalidate every previously approved browser when editing settings.
            if not await db.scalar(
                text("""
                UPDATE gallery.shares SET name=:name,password_hash=coalesce(:password,password_hash),
                    expires_at=now()+make_interval(hours=>:hours),max_views=:max,allow_download=:download,
                    revision=revision+1,views=0
                WHERE id=:sid AND user_id=:uid AND disabled_at IS NULL RETURNING id
            """),
                params,
            ):
                raise Problem(_MISSING, 404)
        # The request transaction rolls back the new link or revision on rejection.
        if not options.allow_download and await db.scalar(
            text("""
            SELECT 1 FROM gallery.share_items i JOIN gallery.library f
            ON f.user_id=i.user_id AND f.asset_id=i.asset_id
            WHERE i.user_id=:uid AND i.share_id=:sid AND f.media_kind IN ('document','unknown')
            LIMIT 1
            """),
            params,
        ):
            raise Problem("Для документов требуется разрешить скачивание.")
        return (await self.owned(db, actor, base, sid))[0]

    async def revoke(self, db: AsyncSession, actor: Actor, sid: UUID) -> Result:
        await db.execute(
            text("""UPDATE gallery.shares SET disabled_at=now(),revision=revision+1
            WHERE user_id=:uid AND id=:sid AND disabled_at IS NULL"""),
            {"uid": actor.id, "sid": sid},
        )
        return Result(message="Ссылка отозвана")

    async def open(
        self, db: AsyncSession, access: ShareAccess, cookie: str
    ) -> tuple[PublicShare, str]:
        sid, revision = self._read(access.token.get_secret_value(), cookie=False)
        params = {"sid": sid, "revision": revision}
        row = (
            await db.execute(
                text("""
            SELECT s.name,s.expires_at,s.allow_download,s.password_hash,s.views,s.max_views
            FROM gallery.shares s JOIN core.users u ON s.user_id=u.id AND u.status='active'
            WHERE s.id=:sid AND s.revision=:revision AND s.disabled_at IS NULL AND s.expires_at>now()
            FOR UPDATE OF s
        """),
                params,
            )
        ).one_or_none()
        if not row:
            raise Problem(_MISSING, 404, "share_expired")
        granted = False
        if cookie:
            try:
                granted = self._read(cookie, cookie=True) == (sid, revision)
            except Problem:
                pass
        if not granted:
            if row.max_views is not None and row.views >= row.max_views:
                raise Problem("Лимит просмотров исчерпан.", 410, "share_limit")
            if row.password_hash and (
                not access.password
                or not await matches(row.password_hash, access.password.get_secret_value())
            ):
                raise Problem(
                    "Неверный пароль." if access.password else "Введите пароль.", 403, "password"
                )
            await db.execute(text("UPDATE gallery.shares SET views=views+1 WHERE id=:sid"), params)
            cookie = self.grants.dumps([sid.hex, revision])
        files = (
            (
                await db.execute(
                    text("""
            SELECT f.asset_id AS id,left(f.title,500) AS title,f.media_kind AS kind,
                coalesce(f.size_bytes,0) AS size,f.duration_ms AS duration,f.mime_type AS mime
            FROM gallery.share_items i JOIN gallery.library f ON f.asset_id=i.asset_id AND f.user_id=i.user_id
            WHERE i.share_id=:sid AND NOT f.is_private AND f.deleted_at IS NULL ORDER BY i.position
        """),
                    params,
                )
            )
            .mappings()
            .all()
        )
        if not files or row.expires_at <= datetime.now(UTC):
            raise Problem(_MISSING, 404)
        return PublicShare(
            id=sid,
            name=row.name,
            expires_at=row.expires_at,
            allow_download=row.allow_download,
            files=[PublicFile.model_validate(f) for f in files],
        ), cookie

    def share_id(self, access: ShareAccess) -> UUID:
        return self._read(access.token.get_secret_value(), cookie=False)[0]

    async def authorize(
        self, db: AsyncSession, cookie: str, sid: UUID, asset: UUID, *, download: bool
    ) -> UUID:
        key, revision = self._read(cookie, cookie=True)
        if key != sid:
            raise Problem(_MISSING, 403)
        owner = await db.scalar(
            text("""
            SELECT s.user_id FROM gallery.shares s JOIN gallery.share_items i ON s.id=i.share_id
            JOIN gallery.library f ON f.user_id=s.user_id AND f.asset_id=i.asset_id
            JOIN core.users u ON u.id=s.user_id AND u.status='active'
            WHERE s.id=:sid AND i.asset_id=:asset AND s.revision=:revision AND s.expires_at>now()
            AND s.disabled_at IS NULL AND NOT f.is_private AND f.deleted_at IS NULL
            AND (s.allow_download OR (NOT :download AND f.media_kind IN ('audio','video','image','animation')))
        """),
            {"asset": asset, "revision": revision, "sid": sid, "download": download},
        )
        if not owner:
            raise Problem("Файл недоступен.", 403)
        return owner
