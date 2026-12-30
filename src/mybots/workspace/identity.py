"""One-time tickets and vault access. No session tokens or codes in the job queue."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
from typing import Literal
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.telegram.errors import TelegramApiError, TelegramTransportError
from mybots.telegram.gateway import TelegramGateway
from mybots.workspace.access import Actor, audit, user_lock
from mybots.workspace.contracts import Link, Problem, Result

_hasher = PasswordHasher()
_limit = asyncio.Semaphore(2)


async def hashed(value: str) -> str:
    async with _limit:
        return await asyncio.to_thread(_hasher.hash, value)


async def matches(digest: str, value: str) -> bool:
    async with _limit:
        try:
            return await asyncio.to_thread(_hasher.verify, digest, value)
        except VerificationError:
            return False


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


async def issue(
    db: AsyncSession, actor: Actor, purpose: Literal["browser", "invite"], base: str
) -> Link:
    actor.check()
    if purpose == "invite":
        actor.manage()
    if not base:
        raise Problem("Адрес приложения ещё не готов. Повторите через минуту.", 503)
    await user_lock(db, actor.id)
    if purpose == "browser":
        await db.execute(
            text("""UPDATE auth.links SET consumed_at=now() WHERE owner_id=:uid
             AND purpose='browser' AND consumed_at IS NULL"""),
            {"uid": actor.id},
        )
    token = secrets.token_urlsafe(32)
    expires = (
        await db.execute(
            text("""
        INSERT INTO auth.links(id,owner_id,digest,purpose,expires_at)
        VALUES(gen_random_uuid(),:uid,:digest,:purpose,now()+make_interval(secs=>:seconds))
        RETURNING expires_at
    """),
            {
                "uid": actor.id,
                "purpose": purpose,
                "digest": _digest(token),
                "seconds": 300 if purpose == "browser" else 86400,
            },
        )
    ).scalar_one()
    return Link(
        url=f"{base}/#/login/{token}"
        if purpose == "browser"
        else f"https://t.me/{base}?start=i_{token}",
        expires_at=expires,
    )


async def consume(
    db: AsyncSession,
    purpose: Literal["browser", "invite"],
    token: str,
    recipient: UUID | None = None,
) -> UUID:
    issuer = await db.scalar(
        text("""
        UPDATE auth.links l SET consumed_at=now(),consumed_by=coalesce(:recipient,l.owner_id)
        FROM core.users u WHERE u.id=l.owner_id AND u.status='active' AND l.digest=:digest
        AND l.purpose=:purpose AND l.consumed_at IS NULL AND l.expires_at>now()
        RETURNING l.owner_id
    """),
        {"recipient": recipient, "digest": _digest(token), "purpose": purpose},
    )
    if issuer is None:
        raise Problem(
            "Ссылка недействительна или уже использована. Запросите новую.", 401, "expired"
        )
    if purpose == "invite" and recipient:
        await db.execute(
            text("""
            INSERT INTO core.members(user_id,approved,approved_by,approved_at)
            VALUES(:uid,true,:issuer,now()) ON CONFLICT (user_id) DO UPDATE SET approved=true,
                approved_at=now(),approved_by=:issuer
        """),
            {"uid": recipient, "issuer": issuer},
        )
        await audit(db, issuer, "invite.accepted", recipient)
    return issuer


async def lock(db: AsyncSession, actor: Actor, *, all_devices: bool = False) -> Result:
    await db.execute(
        text("""UPDATE auth.webapp_sessions SET vault_until=NULL
        WHERE user_id=:uid AND (:all_devices OR id=:sid) AND vault_until IS NOT NULL"""),
        {"uid": actor.id, "sid": actor.session_id, "all_devices": all_devices},
    )
    return Result(message="Сейф закрыт")


async def setup(db: AsyncSession, actor: Actor, pin: str, *, recovered: bool = False) -> Result:
    await user_lock(db, actor.id)
    exists = await db.scalar(
        text("SELECT true FROM auth.vaults WHERE user_id=:uid"), {"uid": actor.id}
    )
    if exists and not recovered:
        actor.open_safe()
    await db.execute(
        text("""INSERT INTO auth.vaults(user_id,pin_hash) VALUES(:uid,:digest)
        ON CONFLICT (user_id) DO UPDATE SET pin_hash=excluded.pin_hash,attempts=0,locked_until=NULL,
             updated_at=now()"""),
        {"uid": actor.id, "digest": await hashed(pin)},
    )
    await db.execute(
        text("""UPDATE auth.links SET consumed_at=now()
        WHERE owner_id=:uid AND purpose='recovery' AND consumed_at IS NULL"""),
        {"uid": actor.id},
    )
    await lock(db, actor, all_devices=True)
    await audit(db, actor.id, "safe.reset" if recovered else "safe.setup")
    return await _open(db, actor)


async def _open(db: AsyncSession, actor: Actor) -> Result:
    sid = await db.scalar(
        text("""UPDATE auth.webapp_sessions SET vault_until=now()+interval '10 minutes'
        WHERE id=:sid AND user_id=:uid AND revoked_at IS NULL AND expires_at>now() RETURNING id"""),
        {"uid": actor.id, "sid": actor.session_id},
    )
    if not sid:
        raise Problem("Откройте приложение заново.", 401)
    return Result(message="Сейф открыт на 10 минут")


async def recover(db: AsyncSession, actor: Actor, gateway: TelegramGateway, secret: str) -> Result:
    await user_lock(db, actor.id)
    sent = await db.scalar(
        text("""
       UPDATE auth.vaults SET recovery_sent_at=now() WHERE user_id=:uid
       AND (recovery_sent_at IS NULL OR recovery_sent_at<now()-interval '2 minutes') RETURNING user_id
    """),
        {"uid": actor.id},
    )
    if not sent:
        raise Problem("Проверьте личный чат. Повторный код можно запросить через две минуты.", 429)
    code = f"{secrets.randbelow(100000000):08d}"
    await db.execute(
        text("""UPDATE auth.links SET consumed_at=now()
        WHERE owner_id=:uid AND purpose='recovery' AND consumed_at IS NULL"""),
        {"uid": actor.id},
    )
    await db.execute(
        text("""
        INSERT INTO auth.links(id,owner_id,digest,purpose,expires_at)
        VALUES(gen_random_uuid(),:uid,:digest,'recovery',now()+interval '10 minutes')
    """),
        {"uid": actor.id, "digest": _recovery_digest(actor, code, secret)},
    )
    try:
        await gateway.send_private_notice(
            actor.telegram_id,
            f"Код для смены PIN сейфа — <code>{code}</code>. Действует 10 минут. Никому не сообщайте код.",
        )
    except (TelegramApiError, TelegramTransportError) as exc:
        raise Problem("Откройте чат с ботом и нажмите «Запустить».", 409) from exc
    return Result(message="Код отправлен в личный чат с ботом")


def _recovery_digest(actor: Actor, code: str, secret: str) -> str:
    return hmac.digest(secret.encode(), f"safe:{actor.id}:{code}".encode(), "sha256").hex()


async def unlock(
    db: AsyncSession, actor: Actor, pin: str, *, code: str | None = None, secret: str = ""
) -> Result:
    await user_lock(db, actor.id)
    row = (
        await db.execute(
            text("""SELECT pin_hash,locked_until>now() AS locked
        FROM auth.vaults WHERE user_id=:uid FOR UPDATE"""),
            {"uid": actor.id},
        )
    ).one_or_none()
    if row is None:
        raise Problem("Сначала задайте PIN.")
    if row.locked:
        raise Problem("Слишком много попыток. Повторите через 15 минут.", 429)
    if code is None:
        ok = await matches(row.pin_hash, pin)
    else:
        ok = bool(
            await db.scalar(
                text("""
            SELECT true FROM auth.links WHERE owner_id=:uid AND digest=:digest AND purpose='recovery'
            AND expires_at>now() AND consumed_at IS NULL
        """),
                {"uid": actor.id, "digest": _recovery_digest(actor, code, secret)},
            )
        )
    if not ok:
        await db.execute(
            text("""UPDATE auth.vaults SET attempts=(attempts+1)%5,
            locked_until=CASE WHEN attempts>=4 THEN now()+interval '15 minutes' END WHERE user_id=:uid"""),
            {"uid": actor.id},
        )
        # A failed verification is the only operation in this endpoint. Persist its counter.
        await db.commit()
        raise Problem("Код недействителен." if code else "Неверный PIN.", 403, "wrong_pin")
    if code:
        return await setup(db, actor, pin, recovered=True)
    await db.execute(
        text("UPDATE auth.vaults SET attempts=0,locked_until=NULL WHERE user_id=:uid"),
        {"uid": actor.id},
    )
    return await _open(db, actor)
