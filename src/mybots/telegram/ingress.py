"""Short durable acceptance transaction for Telegram long polling."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.jobs.models import JobResourceClass
from mybots.jobs.service import JobService
from mybots.telegram.commands import FAST_COMMANDS, parse_command
from mybots.telegram.models import TelegramUpdate
from mybots.telegram.repository import TelegramUpdateRepository


class TelegramIngress:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        jobs: JobService,
        *,
        bot_key: str = "default",
    ) -> None:
        self.sessions = sessions
        self.jobs = jobs
        self.bot_key = bot_key
        self.updates = TelegramUpdateRepository()

    async def initial_offset(self) -> int | None:
        async with self.sessions() as session:
            last = await self.updates.offset(session, self.bot_key)
            return last + 1 if last is not None else None

    async def accept(self, update: TelegramUpdate) -> None:
        async with self.sessions() as session:
            async with session.begin():
                inserted = await self.updates.accept(session, self.bot_key, update)
                if inserted:
                    command = parse_command(update.message.text or "") if update.message else None
                    fast = command is not None and command.name in FAST_COMMANDS
                    await self.jobs.enqueue(
                        session,
                        "telegram_update",
                        JobResourceClass.IO,
                        f"telegram_update:{self.bot_key}:{update.update_id}",
                        {"update_id": update.update_id},
                        priority=0,
                        queue_name="commands" if fast else "default",
                        timeout_seconds=30,
                    )
