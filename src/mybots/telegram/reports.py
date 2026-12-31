"""Private, owner-only Telegram reports generated at delivery time."""

from __future__ import annotations

import csv
import html
import io
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.activity import Activity, commands, links, operations, overview, size_label, totals
from mybots.core.errors import PermanentJobError
from mybots.db.models.telegram import TelegramUpdateRow
from mybots.telegram.commands import REPORT_COMMANDS, ParsedCommand, parse_command
from mybots.telegram.models import parse_update
from mybots.workspace import admin
from mybots.workspace.access import actor_for
from mybots.workspace.contracts import Problem

_USAGE = "Примеры — /logs, /logs 123456789, /stats, /stats 24h, /errors, /user 123456789. Для файла добавьте txt или csv в конце."
_LOG_COLUMNS = [
    "Время UTC",
    "Telegram ID",
    "Имя пользователя",
    "Площадка",
    "Действие",
    "Результат",
    "Файлы",
    "Байты",
    "Ошибка",
    "Тип ссылки",
    "Источник",
]
_STATS_COLUMNS = [
    "Площадка",
    "Пользователи со ссылками",
    "Запросы",
    "Ссылки",
    "С файлом",
    "Файлы",
    "Байты",
    "Ошибки",
]


@dataclass(frozen=True, slots=True)
class Report:
    message: str
    filename: str = ""
    content: bytes = b""


@dataclass(frozen=True, slots=True)
class Query:
    name: str
    uid: int | None
    day: bool
    format: str


def parse_report(cmd: ParsedCommand) -> Query:
    args = cmd.argument.lower().split()
    fmt = args.pop() if args and args[-1] in ("txt", "csv") else ""
    day = cmd.name == "/stats" and args == ["24h"]
    uid = None
    if cmd.name in ("/logs", "/user") and len(args) == 1:
        arg = args[0]
        if arg.isascii() and arg.isdecimal() and len(arg) <= 16 and 0 < int(arg) < 2**52:
            uid = int(arg)
    if (
        cmd.name not in REPORT_COMMANDS
        or (args and not (uid or day))
        or (cmd.name == "/user" and not uid)
    ):
        raise Problem(_USAGE)
    return Query(cmd.name, uid, day, fmt)


def _csv(rows: list[list[str]]) -> bytes:
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter=";")
    for row in rows:
        writer.writerow(
            ["'" + cell if cell.lstrip().startswith(("=", "+", "-", "@")) else cell for cell in row]
        )
    return out.getvalue().encode("utf-8-sig")


def _summary(row: list[str]) -> str:
    source, users, requests, urls, delivered, count, size, errors = row
    if source == "Всего":
        return (
            f"Прислали ссылки — {users} чел. · запросов — {requests}\n"
            f"Ссылок — {urls} · с файлами — {delivered} · ошибок — {errors}\n"
            f"Отправлено файлов — {count} · {size_label(int(size))}"
        )
    return f"{source} · ссылок {urls} · файлов {count} · {size_label(int(size))} · ошибок {errors}"


def _history_message(title: str, events: list[Activity], q: Query) -> Report:
    # Cut at an event boundary, so the last URL or HTML tag is never truncated.
    blocks: list[str] = []
    remaining = 3400
    for event in events:
        remaining -= len(event.line()) + 2
        if remaining < 0:
            target = f" {q.uid}" if q.uid else ""
            blocks.append(f"Продолжение в файле — {q.name}{target} txt")
            break
        block = html.escape(event.description())
        if event.source_url:
            address = html.escape(event.source_url)
            block += f'\n<b>{event.source_label}</b> → <a href="{address}">{address}</a>'
        blocks.append(block)
    body = "\n\n".join(blocks) or "Записей пока нет."
    return Report(f"<b>{html.escape(title)}</b>\n\n" + body)


async def render_report(db: AsyncSession, q: Query, owner: int, user_id: UUID) -> Report:
    actor = await actor_for(db, user_id, owner)
    actor.manage(owner=True)
    suffix = f" · ID {q.uid}" if q.uid else ""
    profile = ""
    if q.uid:
        target = await db.scalar(
            text("SELECT user_id FROM core.telegram_identities WHERE telegram_user_id=:uid"),
            {"uid": q.uid},
        )
        if target is None:
            return Report("Пользователь с этим ID не найден.")
        if q.name == "/user":
            user = (await admin.people(db, actor, owner, uid=target)).users[0]
            profile = (
                f"{' '.join(user.name.split())[:100]} · @{user.username or '—'} · {user.status}\n"
                f"Медиатека — {user.files} файл. · {size_label(user.size)}\n"
                f"Активность — {user.last_seen:%d.%m.%Y %H:%M} UTC\n\n"
            )
    if q.name in ("/stats", "/user"):
        title = (
            "Статистика бота" + suffix + (" · последние 24 часа" if q.day else " · за всё время")
        )
        rows = await totals(db, q.uid, q.day)
        table = [
            [
                "Период",
                "Telegram ID",
                *_STATS_COLUMNS,
                "Активные в ЛС",
                "Сообщения в ЛС",
                "Команды в ЛС",
                "Публикации в каналах",
            ],
            *[["24h" if q.day else "всё время", str(q.uid or "все"), *row] for row in rows],
        ]
        summary = await overview(db, q.uid, q.day)
        table[1].extend(summary)
        for row in table[2:]:
            row.extend([""] * len(summary))
        active, messages, verbs, copies = summary
        lines = [
            f"В личке — {active} чел. · сообщений {messages} · команд {verbs}",
            f"Публикаций в каналах — {copies}\n",
            *[_summary(row) for row in rows],
        ]
    else:
        errors = q.name == "/errors"
        limit = 1000 if q.format else 10
        title = ("Последние ошибки" if errors else "Последние действия") + suffix
        events = await links(db, q.uid, limit, errors=errors)
        events.extend(await operations(db, q.uid, limit, errors=errors))
        if not errors:
            events.extend(await commands(db, q.uid, limit))
        recent = sorted(events, key=lambda e: e.at, reverse=True)[:limit]
        if not q.format:
            return _history_message(title, recent, q)
        lines = [event.line() for event in recent]
        table = [_LOG_COLUMNS, *[event.fields() for event in recent]]
    body = profile + ("\n".join(lines) or "Записей пока нет.")
    if q.format:
        filename = (
            f"MyBots-{q.name[1:]}{f'-{q.uid}' if q.uid else ''}{'-24h' if q.day else ''}.{q.format}"
        )
        content = (
            _csv(table) if q.format == "csv" else (title + "\n\n" + body + "\n").encode("utf-8")
        )
        return Report(html.escape(title), filename, content)
    if len(body) > 3400:
        body = (
            body[:3400].rsplit("\n", 1)[0]
            + f"\n… Продолжение в файле — {q.name}{f' {q.uid}' if q.uid else ' 24h' if q.day else ''} txt"
        )
    return Report(f"<b>{html.escape(title)}</b>\n\n" + html.escape(body))


async def requested_report(
    db: AsyncSession, update_id: int, chat: int, user_id: UUID, owner: int | None
) -> Report:
    # A queued export must not survive revocation or be redirected to a different chat.
    denied = PermanentJobError("Report unavailable", "delivery_disabled")
    if owner is None or chat != owner:
        raise denied
    update = await db.get(TelegramUpdateRow, update_id)
    msg = parse_update(update.raw_payload).message if update else None
    if not (
        msg
        and msg.from_user
        and msg.from_user.id == chat
        and msg.chat.id == chat
        and msg.chat.type == "private"
        and (cmd := parse_command(msg.text or ""))
    ):
        raise denied
    try:
        return await render_report(db, parse_report(cmd), owner, user_id)
    except Problem:
        raise denied from None
