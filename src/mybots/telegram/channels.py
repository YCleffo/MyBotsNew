"""Consent and source routing for an owner's private Telegram downloads."""

from __future__ import annotations

import asyncio
import html
import re
from collections.abc import Mapping
from typing import Any, cast
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.core.ids import new_id
from mybots.core.presentation import source_caption
from mybots.db.models.sources import SourceRow
from mybots.db.repositories.delivery import DeliveryRepositoryImpl
from mybots.delivery.models import Delivery, DeliveryTargetKind
from mybots.jobs.models import JobResourceClass
from mybots.jobs.service import JobService
from mybots.telegram.errors import TelegramApiError, TelegramTransportError
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.models import TelegramMessage
from mybots.workspace.contracts import Channel, ChannelAction, ChannelOp, Problem

_OPERATIONS: dict[str, ChannelOp] = {
    "/bind": "bind",
    "/unbind": "unbind",
    "/mirroron": "enable",
    "/mirroroff": "disable",
}
CHANNEL_COMMANDS = {*_OPERATIONS, "/mirrors"}
_ALIASES = {
    "yt": "youtube",
    "inst": "instagram",
    "ig": "instagram",
    "th": "threads",
    "tt": "tiktok",
    "sp": "spotify",
    "ym": "yandex_music",
    "sc": "soundcloud",
    "tw": "twitter",
    "pin": "pinterest",
    "fb": "facebook",
    "rt": "rutube",
    "rd": "reddit",
    "x": "twitter",
    "web": "generic_web",
    "direct": "generic_web",
}
_BIND_HELP = "Ответьте на пересланный пост командой /bind yt или напишите /bind yt @channel. Ключи — /sources."
_BINDINGS = """
FROM mirror.rules r
JOIN mirror.targets t ON t.id=r.target_id AND t.owner_user_id=r.owner_user_id
JOIN sources.sources s ON s.id=r.source_id
WHERE r.owner_user_id=:owner AND t.kind='telegram_chat' AND t.enabled
  AND r.match_config->>'mode'='telegram_copy'
"""


def parse_channel(value: str, raw: Mapping[str, Any]) -> int | str | None:
    if value:
        if re.fullmatch(r"-100[0-9]{5,15}", value):
            return int(value)
        return value if re.fullmatch(r"@[a-zA-Z][a-zA-Z0-9_]{3,31}", value) else None
    reply = raw.get("reply_to_message") or raw
    origin: dict[str, Any] = reply.get("forward_origin") or {}
    channel: dict[str, Any] = origin.get("chat") or reply.get("forward_from_chat") or {}
    if channel.get("type") == "channel" and type(channel.get("id")) is int:
        return int(channel["id"])
    return None


async def list_channels(session: AsyncSession, owner: UUID) -> list[Channel]:
    rows = await session.execute(
        text(
            """
        SELECT s.adapter_key AS key,s.title AS source,t.public_config->>'title' AS title,r.enabled,
        (SELECT d.status FROM mirror.events e JOIN delivery.deliveries d ON d.id=e.delivery_id
         WHERE e.rule_id=r.id ORDER BY d.created_at DESC LIMIT 1) as last_status
    """
            + _BINDINGS
            + " ORDER BY s.sort_order,s.adapter_key"
        ),
        {"owner": owner},
    )
    return [Channel.model_validate(row) for row in rows.mappings()]


async def channel_command(
    session: AsyncSession,
    gateway: TelegramGateway,
    owner: UUID,
    message: TelegramMessage,
    command: str,
    argument: str,
) -> str:
    if (
        message.chat.type != "private"
        or message.from_user is None
        or message.chat.id != message.from_user.id
    ):
        return "Настройки каналов доступны только в личной переписке с ботом."
    if command == "/mirrors":
        rows = await list_channels(session, owner)
        if not rows:
            return "Нет привязанных каналов. " + _BIND_HELP
        lines = [
            f"{html.escape(row.source)} ({html.escape(row.key)}) → {html.escape(row.title)}"
            f" — {'включено' if row.enabled else 'на паузе'}"
            for row in rows
        ]
        return (
            "<b>Мои каналы</b>\n"
            + "\n".join(lines)
            + "\n\n/mirroron yt · /mirroroff yt · /unbind yt"
        )
    parts = argument.split()
    if len(parts) > (2 if command == "/bind" else 1):
        return _BIND_HELP
    target = (
        parse_channel(parts[1] if len(parts) > 1 else "", message.raw or {})
        if command == "/bind"
        else None
    )
    change = ChannelAction(
        op=_OPERATIONS[command],
        source=parts[0][:48] if parts else "",
        target=str(target) if target else None,
    )
    try:
        return html.escape(
            await change_channel(session, gateway, owner, message.from_user.id, change)
        )
    except Problem as exc:
        return html.escape(str(exc))


async def change_channel(
    session: AsyncSession,
    gateway: TelegramGateway,
    owner: UUID,
    telegram_id: int,
    change: ChannelAction,
) -> str:
    op = change.op
    key = change.source.lower()
    key = _ALIASES.get(key, key)
    source = None
    if key:
        source = await session.scalar(select(SourceRow).where(SourceRow.adapter_key == key))
        if source is None or (not source.enabled and op in {"bind", "enable"}):
            raise Problem("Такой источник недоступен. Список ключей — /sources.", 404)
    if op in {"enable", "disable"}:
        enabled = op == "enable"
        condition = " AND source_id=:source" if source else ""
        changed = (
            await session.execute(
                text(
                    """
            UPDATE mirror.rules SET enabled=:enabled, updated_at=now()
            WHERE owner_user_id=:owner AND match_config->>'mode'='telegram_copy'
        """
                    + condition
                    + " RETURNING id"
                ),
                {"owner": owner, "source": source.id if source else None, "enabled": enabled},
            )
        ).all()
        if not changed:
            raise Problem("Нет привязок. " + _BIND_HELP, 404)
        return (
            "Включена публикация новых загрузок с подписью и ссылкой на источник."
            if enabled
            else "Публикация остановлена."
        ) + f" Каналов по источникам — {len(changed)}."
    if source is None:
        raise Problem(_BIND_HELP)
    if op == "unbind":
        removed = await session.scalar(
            text("""
            DELETE FROM mirror.rules WHERE owner_user_id=:owner AND source_id=:source
            AND match_config->>'mode'='telegram_copy' RETURNING target_id
        """),
            {"owner": owner, "source": source.id},
        )
        if removed is None:
            raise Problem("Для этого источника канал не задан.", 404)
        await session.execute(
            text("""DELETE FROM mirror.targets WHERE id=:id AND owner_user_id=:owner
          AND NOT EXISTS (SELECT 1 FROM mirror.rules WHERE target_id=:id)"""),
            {"id": removed, "owner": owner},
        )
        return "Привязка удалена."
    target = parse_channel(change.target or "", {})
    if target is None:
        raise Problem(_BIND_HELP)
    try:
        async with asyncio.timeout(10):
            channel = await gateway.posting_channel(target, telegram_id)
    except (TelegramTransportError, TimeoutError) as exc:
        raise Problem("Telegram не ответил. Повторите проверку позже.", 503) from exc
    except TelegramApiError as exc:
        if exc.retryable:
            raise Problem("Telegram временно недоступен. Повторите проверку позже.", 503) from exc
        channel = None
    if not channel:
        raise Problem(
            "Не удалось подтвердить права. У вас и у бота должно быть право публиковать в этом канале.",
            403,
            "channel_rights",
        )
    channel_id, title = channel
    title = " ".join(title.split())[:80]
    target_id = await session.scalar(
        text("""
        INSERT INTO mirror.targets(id,owner_user_id,kind,name,target_key,public_config)
        VALUES (:id,:owner,'telegram_chat',:name,:channel,jsonb_build_object('mode','telegram_copy','title',CAST(:title AS text)))
        ON CONFLICT(owner_user_id,name) DO UPDATE SET target_key=EXCLUDED.target_key,
            enabled=true,public_config=EXCLUDED.public_config,updated_at=now()
        WHERE mirror.targets.public_config->>'mode'='telegram_copy'
        RETURNING id
    """),
        {
            "id": new_id(),
            "owner": owner,
            "name": f"telegram:{source.id}",
            "channel": str(channel_id),
            "title": title,
        },
    )
    if target_id is None:
        raise Problem("Это имя назначения занято. Обратитесь к администратору.", 409)
    await session.execute(
        text("""
        INSERT INTO mirror.rules(id,owner_user_id,target_id,source_id,enabled,match_config)
        VALUES (:id,:owner,:target,:source,false,jsonb_build_object('mode','telegram_copy'))
        ON CONFLICT(owner_user_id,source_id) WHERE match_config->>'mode'='telegram_copy'
            AND source_id IS NOT NULL
        DO UPDATE SET target_id=EXCLUDED.target_id,enabled=false,updated_at=now()
    """),
        {"id": new_id(), "owner": owner, "target": target_id, "source": source.id},
    )
    return f"{source.title} → {title}.\nПубликация пока выключена. Для новых загрузок включите /mirroron {key}."


async def enqueue_copies(
    session: AsyncSession, delivery: Delivery, jobs: JobService, repository: DeliveryRepositoryImpl
) -> None:
    """Called in the same transaction that acknowledges the original, after all batches."""
    if (
        not delivery.download_request_id
        or not delivery.telegram_chat_id
        or delivery.telegram_chat_id <= 0
    ):
        return
    rows = (
        await session.execute(
            text(
                """
        SELECT r.id,t.target_key,
            ARRAY(SELECT di.telegram_message_id
                FROM delivery.delivery_items di
                JOIN media.assets a ON a.id=di.asset_id
                JOIN media.media_items m ON m.id=a.media_item_id
                WHERE di.delivery_id=:delivery AND di.status='sent'
                AND di.telegram_message_id IS NOT NULL AND m.source_id=r.source_id
                ORDER BY di.position)
    """
                + _BINDINGS
                + """
        AND r.enabled AND s.enabled
        AND NOT EXISTS (
            SELECT 1 FROM downloads.request_items qi
            WHERE qi.request_id=:request AND qi.source_id=r.source_id
            AND (qi.options->>'operator_auth'='true' OR qi.options->>'skip_mirror'='true')
        )
        AND EXISTS(SELECT 1 FROM downloads.requests q JOIN core.telegram_identities i ON i.user_id=q.user_id
            WHERE q.id=:request AND q.user_id=r.owner_user_id AND q.created_at>=r.updated_at
            AND i.telegram_user_id=:sender)
    """
            ),
            {
                "owner": delivery.user_id,
                "request": delivery.download_request_id,
                "delivery": delivery.id,
                "sender": delivery.telegram_chat_id,
            },
        )
    ).all()
    for rule, channel, values in rows:
        ids = cast(list[int], values)
        for index in range(0, len(ids), 100):
            key = f"mirror:{delivery.id}:{rule}:{index}"
            intent = await repository.create_intent(
                session,
                user_id=delivery.user_id,
                chat_id=None,
                telegram_chat_id=int(channel),
                reply_to_message_id=None,
                message_thread_id=None,
                idempotency_key=key,
                target_kind=DeliveryTargetKind.MIRROR,
            )
            job, created = await jobs.enqueue(
                session,
                "delivery",
                JobResourceClass.TELEGRAM,
                key,
                {
                    "delivery_id": str(intent.id),
                    "rule": str(rule),
                    "from_chat": delivery.telegram_chat_id,
                    "message_ids": ids[index : index + 100],
                    "source_request_id": str(delivery.download_request_id),
                },
                owner_user_id=delivery.user_id,
                priority=35,
                concurrency_key=f"mirror:{rule}",
            )
            await repository.set_queued(session, intent.id, job.id)
            if created:
                await session.execute(
                    text(
                        "INSERT INTO mirror.events(id,rule_id,delivery_id) VALUES(:id,:rule,:delivery)"
                    ),
                    {"id": new_id(), "rule": rule, "delivery": intent.id},
                )


async def index_links(
    session: AsyncSession,
    delivery: Delivery,
    jobs: JobService,
    repository: DeliveryRepositoryImpl,
    *,
    save: bool = True,
) -> None:
    """Archive eligible cards after confirmed delivery. Channel copies contain only canonical links."""
    if not delivery.download_request_id or delivery.target_kind != DeliveryTargetKind.TELEGRAM:
        return
    records = await session.execute(
        text("""
        SELECT DISTINCT s.adapter_key,s.title,m.canonical_url,m.title,p.audio_archive,
              r.id AS rule,t.target_key
        FROM downloads.requests q JOIN downloads.request_items i ON i.request_id=q.id AND i.status='completed'
        JOIN sources.sources s ON s.id=i.source_id AND s.capabilities->>'links_only'='true'
        JOIN media.origins o ON o.request_item_id=i.id JOIN media.media_items m ON m.id=o.media_item_id
        CROSS JOIN core.bot_policy p JOIN core.telegram_identities a ON a.user_id=:uid AND a.telegram_user_id=:chat
        LEFT JOIN mirror.rules r ON r.owner_user_id=q.user_id AND r.source_id=s.id AND r.enabled
            AND r.match_config->>'mode'='telegram_copy' AND r.updated_at<=q.created_at
            AND i.options->>'skip_mirror' IS DISTINCT FROM 'true'
        LEFT JOIN mirror.targets t ON t.id=r.target_id AND t.owner_user_id=q.user_id AND t.enabled
        WHERE q.id=:rid AND q.user_id=:uid AND m.metadata->>'content_kind'='bookmark'
    """),
        {
            "uid": delivery.user_id,
            "rid": delivery.download_request_id,
            "chat": delivery.telegram_chat_id,
        },
    )
    groups: dict[tuple[UUID, int], list[str]] = {}
    for source, source_title, url, title, archive, rule, target in records:
        if save and archive:
            await session.execute(
                text("""
                INSERT INTO gallery.bookmarks(id,user_id,source_key,url,title)
                VALUES(gen_random_uuid(),:uid,:source,:url,:title)
                ON CONFLICT(user_id,url) DO UPDATE SET saved_at=now(),title=excluded.title
            """),
                {"uid": delivery.user_id, "source": source, "url": url, "title": title},
            )
        if target:
            groups.setdefault((rule, int(target)), []).append(source_caption(url, source_title))
    for (rule, channel), links in groups.items():
        for index, caption in enumerate(links):
            key = f"card:{delivery.id}:{rule}:{index}"
            intent = await repository.create_intent(
                session,
                user_id=delivery.user_id,
                chat_id=None,
                telegram_chat_id=channel,
                reply_to_message_id=None,
                message_thread_id=None,
                idempotency_key=key,
                target_kind=DeliveryTargetKind.MIRROR,
            )
            job, created = await jobs.enqueue(
                session,
                "delivery",
                JobResourceClass.TELEGRAM,
                key,
                {
                    "delivery_id": str(intent.id),
                    "rule": str(rule),
                    "from_chat": delivery.telegram_chat_id,
                    "message_ids": [],
                    "source_request_id": str(delivery.download_request_id),
                    "text": caption,
                    "card": True,
                },
                owner_user_id=delivery.user_id,
                priority=35,
                concurrency_key=f"mirror:{rule}",
            )
            await repository.set_queued(session, intent.id, job.id)
            if created:
                await session.execute(
                    text(
                        "INSERT INTO mirror.events(id,rule_id,delivery_id) VALUES(:id,:rule,:delivery)"
                    ),
                    {"id": new_id(), "rule": rule, "delivery": intent.id},
                )


async def still_bound(session: AsyncSession, delivery: Delivery, rule: UUID) -> bool:
    return bool(
        await session.scalar(
            text(
                "SELECT true "
                + _BINDINGS
                + """
        AND r.id=:rule AND r.enabled AND s.enabled AND t.target_key=:channel AND r.updated_at<=:created
        AND EXISTS (SELECT 1 FROM core.users u WHERE u.id=r.owner_user_id AND u.status='active')
    """
            ),
            {
                "rule": rule,
                "owner": delivery.user_id,
                "channel": str(delivery.telegram_chat_id),
                "created": delivery.created_at,
            },
        )
    )
