"""Long-polling loop with bounded backoff and explicit readiness."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import structlog

from mybots.telegram.errors import TelegramApiError
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.models import TelegramUpdate

log = structlog.get_logger(__name__)
UpdateHandler = Callable[[TelegramUpdate], Awaitable[None]]


class TelegramPollingService:
    def __init__(
        self,
        gateway: TelegramGateway,
        handler: UpdateHandler,
        *,
        initial_offset: int | None = None,
        timeout_seconds: int = 50,
    ) -> None:
        self._gateway = gateway
        self._handler = handler
        self._offset = initial_offset
        self._timeout = timeout_seconds
        self._stopping = asyncio.Event()
        self.last_successful_poll: float | None = None

    async def check_readiness(self) -> None:
        me = await self._gateway.get_me()
        log.info("telegram_gateway_ready", bot_id=me.id, username=me.username)

    def stop(self) -> None:
        self._stopping.set()

    async def run(self) -> None:
        delay = 1.0
        while not self._stopping.is_set():
            try:
                updates = await self._gateway.get_updates(
                    offset=self._offset, poll_timeout=self._timeout
                )
                delay = 1.0
                for update in updates:
                    if self._stopping.is_set():
                        return
                    # The handler owns durable acceptance and advances offset only after it commits.
                    await self._handler(update)
                    self._offset = update.update_id + 1
            except TelegramApiError as exc:
                if exc.permanent:
                    raise
                delay = float(exc.retry_after) if exc.retry_after else min(delay * 2, 60.0)
                log.warning(
                    "telegram_poll_retry", code=exc.code, status=exc.status_code, delay=delay
                )
                await self._sleep_or_stop(delay)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                delay = min(delay * 2, 60.0)
                log.warning("telegram_poll_transport_retry", error=type(exc).__name__, delay=delay)
                await self._sleep_or_stop(delay)

    async def _sleep_or_stop(self, delay: float) -> None:
        try:
            await asyncio.wait_for(self._stopping.wait(), timeout=delay)
        except TimeoutError:
            pass
