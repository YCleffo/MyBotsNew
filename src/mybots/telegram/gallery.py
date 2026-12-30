"""Telegram presentation of the shared media library."""

from __future__ import annotations

import html
import re
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.ext.asyncio import AsyncSession

from mybots.workspace.access import Actor
from mybots.workspace.contracts import Filter, SendFiles
from mybots.workspace.library import browse
from mybots.workspace.requests import Operations, Target

_KINDS = {"video": "Видео", "audio": "Аудио", "image": "Фото", "document": "Файл"}


async def gallery_command(
    session: AsyncSession,
    ops: Operations,
    actor: Actor,
    target: Target,
    command: str,
    argument: str,
) -> str | None:
    get = command == "/get"
    term = " ".join(argument.split())
    if get and not re.fullmatch(r"[a-fA-F0-9]{12}", term):
        return "Выберите файл из /gallery."
    if len(term) > 150:
        return "В поиске по галерее можно указать до 150 символов."
    files = (
        await browse(
            session,
            actor,
            Filter(q="" if get else term, limit=2 if get else 12),
            short_id=term if get else None,
        )
    ).items
    if get:
        if len(files) != 1:
            return "Файл недоступен. Проверьте /gallery."
        await ops.send(
            session,
            actor,
            SendFiles(ids=[files[0].id], key=uuid5(NAMESPACE_URL, f"gallery:{target.update_id}")),
            target,
        )
        return None
    if not files:
        return (
            "Совпадений нет. Попробуйте /gallery без фильтра."
            if term
            else "В вашей галерее пока нет файлов."
        )
    lines = ["<b>Моя галерея</b>", "Нажмите команду у файла, чтобы получить его ещё раз.\n"]
    for file in files:
        name = " ".join((file.title or file.author or "").split())[:64]
        label = " · ".join((file.source_title, _KINDS.get(file.kind, "Файл"), name))
        lines.append(f"/get_{str(file.id)[-12:]}  {file.created_at:%d.%m}  {html.escape(label)}")
    lines.append("\nДо 12 последних совпадений. Пример поиска — <code>/gallery YouTube</code>.")
    return "\n".join(lines)
