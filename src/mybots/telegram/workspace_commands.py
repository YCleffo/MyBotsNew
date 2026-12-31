"""Telegram formatting and command grammar only. Shared services own policy and access."""

from __future__ import annotations

import html

from sqlalchemy.ext.asyncio import AsyncSession

from mybots.telegram.commands import ParsedCommand, parse_command
from mybots.telegram.models import TelegramMessage
from mybots.workspace import admin, identity
from mybots.workspace.access import Actor
from mybots.workspace.contracts import AccessChange, ChangePolicy, Problem
from mybots.workspace.runtime import Workspace

PC_COMMANDS = {"/pc_on", "/pc_off", "/pc_auto", "/pc_status", "/pc_60"}
ADMIN_COMMANDS = {
    *PC_COMMANDS,
    "/users",
    "/user",
    "/user_on",
    "/user_off",
    "/searchusername",
    "/tgn",
    "/approve",
    "/cookie",
    "/log",
    "/off",
    "/on",
    "/mon",
    "/moff",
    "/admin",
}

ADMIN_HELP = (
    "<b>Управление ботом</b>\n"
    "/guide — мой гид · /guide user — версия для пересылки\n"
    "/users · /user ID · /searchusername имя\n"
    "/approve ID · /approve · /tgn · /user_on ID · /user_off ID\n"
    "/cookie — профили доступа · /log — текущий уровень журнала"
)


def admin_help(*, owner: bool, telegram_only: bool) -> str:
    if not owner:
        return ADMIN_HELP
    archive = "" if telegram_only else "\n/mon · /moff — архив аудио и ссылок"
    return (
        ADMIN_HELP + "\n\n<b>Владелец</b>\n"
        "/off · /on — отложить или возобновить загрузки\n"
        "/log 0–3 — изменить уровень журнала"
        + archive
        + "\n/logs · /logs ID · /errors · /stats · /stats 24h · /user ID\n"
        "Для файла добавьте txt или csv, например /stats 24h csv.\n"
        "/pc_status · /pc_60 · /pc_auto · /pc_on · /pc_off — помощь ПК"
    )


PAGES = {
    "/app": "",
    "/gallery": "",
    "/safe": "safe",
    "/music": "music",
    "/playlists": "playlists",
    "/upload": "add",
    "/files": "files",
    "/settings": "settings",
    "/shares": "shares",
    "/admin": "admin",
    "/queue": "queue",
    "/status": "queue",
    "/mirrors": "channels",
    "/history": "queue",
    "/help": "",
    "/start": "",
}


def private_only(message: TelegramMessage) -> None:
    if (
        not message.from_user
        or message.chat.type != "private"
        or message.from_user.id != message.chat.id
    ):
        raise Problem("Команда доступна в личном чате с ботом.")


def markup(message: TelegramMessage, ws: Workspace | None) -> dict[str, object] | None:
    if not ws or not ws.base or message.chat.type != "private":
        return None
    command = parse_command(message.text or "")
    if command is None or command.name not in PAGES:
        return None
    page = PAGES[command.name]
    # Telegram adds its own launch fragment. Use a query parameter for navigation.
    url = ws.base + "/" + (f"?page={page}" if page else "")
    return {"inline_keyboard": [[{"text": "Открыть MyBots", "web_app": {"url": url}}]]}


async def handle_admin(
    db: AsyncSession, actor: Actor, ws: Workspace, cmd: ParsedCommand
) -> str | None:
    actor.manage()
    name, arg = cmd.name, cmd.argument.strip()
    owner = ws.ops.settings.telegram.owner_id
    if name in PC_COMMANDS:
        actor.manage(owner=True)
        local = "NVENC" if ws.video.nvenc else "CPU"
        status = ws.pc.command(name) if ws.pc else "Помощь ПК не настроена."
        return f"Локальное кодирование — {local}.\n{status}"
    if name == "/approve" and not arg:
        if not ws.bot:
            ws.bot = (await ws.gateway.get_me()).username or ""
        link = await identity.issue(db, actor, "invite", ws.bot)
        await ws.gateway.send_private_notice(
            actor.telegram_id,
            "Одноразовое приглашение на 24 часа. Перешлите саму ссылку нужному человеку.\n"
            f"<code>{html.escape(link.url)}</code>",
        )
        return None
    if name in ("/users", "/tgn", "/searchusername", "/user", "/user_on", "/user_off", "/approve"):
        if name not in ("/users", "/tgn") and not arg:
            return f"Пример — <code>{name} 123456789</code>"
        if name == "/searchusername":
            arg = arg.lstrip("@")
        whole = name in ("/user_on", "/user_off", "/approve", "/user")
        if whole and not arg.isdecimal():
            return "Укажите точный Telegram ID из /users."
        result = await admin.people(db, actor, owner, arg, pending=name == "/tgn", limit=25)
        if whole:
            targets = [u for u in result.users if str(u.telegram_id) == arg]
            if len(targets) != 1:
                return "Пользователь с этим ID не найден."
            user = targets[0]
            if name != "/user":
                action = AccessChange(
                    action="block"
                    if name == "/user_off"
                    else "approve"
                    if name == "/approve"
                    else "restore"
                )
                return (
                    await admin.change_access(
                        db, actor, owner, user.id, action, ws.ops.downloads, ws.ops.jobs
                    )
                ).message
            return (
                f"<b>{html.escape(user.name[:100])}</b> · <code>{user.telegram_id}</code>\n"
                f"@{html.escape(user.username or '—')} · {user.status}\nЗагрузки — {user.downloads}\n"
                f"Файлы — {user.files} · {user.size / 1048576:.1f} МБ\nАктивность — {user.last_seen:%d.%m.%Y %H:%M} UTC"
            )
        lines = [f"Пользователи · {result.total}"]
        for user in result.users:
            status = "админ" if user.admin else ("активен" if user.status == "active" else "закрыт")
            lines.append(
                f"<code>{user.telegram_id}</code> · {html.escape((user.username or user.name)[:42])} · {status}"
            )
        return "\n".join(lines)
    if name == "/cookie":
        status = await admin.profile_health(db, actor, ws.profiles)
        return (
            "<b>Профили доступа</b>\n"
            + "\n".join(
                f"{p.source} · доступны {p.usable}/{p.count} · пауза {p.cooldown} · карантин {p.quarantined}"
                for p in status
            )
            + "\nПроверка локальных файлов, без запросов к сайтам."
        )
    if name == "/admin":
        return admin_help(owner=actor.owner, telegram_only=ws.ops.settings.runtime.telegram_only)
    if name == "/log" and arg not in ("0", "1", "2", "3"):
        return f"Уровень — {actor.policy.log_level}. Используйте /log 0, 1, 2 или 3."
    change = (
        ChangePolicy(log_level=int(arg))
        if name == "/log"
        else (
            ChangePolicy(maintenance=name == "/off")
            if name in ("/on", "/off")
            else ChangePolicy(audio_archive=name == "/mon")
        )
    )
    await admin.set_policy(db, actor, change)
    return {
        "/off": "Новые загрузки отложены до /on. Доступ владельца сохранён.",
        "/on": "Загрузки возобновлены. Отложенные запросы вернулись в очередь.",
        "/mon": "Архив аудио и ссылок включён.",
        "/moff": "Архив аудио и ссылок выключен.",
        "/log": f"Уровень журнала — {arg}.",
    }[name]
