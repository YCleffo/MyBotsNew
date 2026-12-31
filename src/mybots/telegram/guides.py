"""Private phone guides. Resolve the recipient's role when delivering a queued file."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from mybots.config import load_settings
from mybots.core.errors import PermanentJobError
from mybots.delivery.models import Delivery, DeliveryTargetKind
from mybots.telegram.commands import ParsedCommand
from mybots.workspace.access import actor_for
from mybots.workspace.contracts import Problem


def guide_request(command: ParsedCommand, *, telegram_only: bool) -> str:
    extension = "md" if command.name == "/guide_md" else "txt"
    topic = command.argument.strip().lower()
    if not topic:
        return extension
    if topic == "user" or (topic == "library" and not telegram_only):
        return f"{topic}.{extension}"
    options = "/guide · /guide_md · /guide user"
    raise Problem(options if telegram_only else options + " · /guide library")


async def requested_guide(
    db: AsyncSession, delivery: Delivery, chat_id: int, request: object
) -> tuple[Path, str]:
    settings = load_settings()
    if delivery.target_kind != DeliveryTargetKind.TELEGRAM or chat_id <= 0:
        raise PermanentJobError("Private guide required", "delivery_disabled")
    try:
        actor = await actor_for(db, delivery.user_id, settings.telegram.owner_id)
        actor.check()
    except Problem as exc:
        raise PermanentJobError("Guide unavailable", "delivery_disabled") from exc
    if actor.telegram_id != chat_id or not isinstance(request, str):
        raise PermanentJobError("Invalid guide recipient", "delivery_disabled")

    # The queue holds only a public topic or a format. It cannot assign privileges.
    topic, _, extension = request.rpartition(".")
    if extension not in {"md", "txt"} or request not in {
        extension,
        f"user.{extension}",
        f"library.{extension}",
    }:
        raise PermanentJobError("Invalid guide", "delivery_disabled")
    if topic == "library" and not settings.runtime.telegram_only:
        stem, title = "MyBots-Library", "Медиатека"
    elif not topic and actor.owner:
        stem, title = "MyBots-Owner", "Владелец"
    elif not topic and actor.admin:
        stem, title = "MyBots-Admin", "Администратор"
    else:
        stem, title = "MyBots", "Гид пользователя"
    path = Path(__file__).with_name(f"{stem}.{extension}")
    if not path.is_file():
        raise PermanentJobError("Guide missing", "asset_file_missing")
    return path, f"MyBots · {title}"
