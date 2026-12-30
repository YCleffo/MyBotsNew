"""Long-polling loop with bounded backoff and explicit readiness."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from tempfile import NamedTemporaryFile, gettempdir

import structlog

from mybots.telegram.errors import TelegramApiError, TelegramTransportError
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.models import TelegramUpdate

log = structlog.get_logger(__name__)
UpdateHandler = Callable[[TelegramUpdate], Awaitable[None]]
POLL_HEARTBEAT = Path(gettempdir()) / "mybots-telegram-poll"


def _write_heartbeat(path: Path, timestamp: float, workers_ready: bool) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="ascii") as stream:
        pending = Path(stream.name)
        stream.write(f"{timestamp} {int(workers_ready)}")
    try:
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


class TelegramPollingService:
    def __init__(
        self,
        gateway: TelegramGateway,
        handler: UpdateHandler,
        *,
        initial_offset: int | None = None,
        timeout_seconds: int = 50,
        verify_owner: Callable[[], Awaitable[None]] | None = None,
        heartbeat: Path | None = None,
        workers_ready: Callable[[], bool] | None = None,
    ) -> None:
        self._gateway = gateway
        self._handler = handler
        self._offset = initial_offset
        self._timeout = timeout_seconds
        self._stopping = asyncio.Event()
        self._verify_owner = verify_owner
        self._heartbeat = heartbeat
        self._workers_ready = workers_ready
        self.last_successful_poll: float | None = None

    async def check_readiness(self) -> None:
        me = await self._gateway.get_me()
        log.info("telegram_gateway_ready", bot_id=me.id, username=me.username)
        try:
            async with asyncio.timeout(5):
                await self._gateway.sync_private_commands()
        except (TimeoutError, TelegramApiError, TelegramTransportError):
            log.warning("telegram_menu_sync_failed", bot_id=me.id)

    def stop(self) -> None:
        self._stopping.set()

    async def run(self) -> None:
        delay = 1.0
        ready = False
        while not self._stopping.is_set():
            if self._verify_owner is not None:
                await self._verify_owner()
            try:
                if not ready:
                    await self.check_readiness()
                    ready = True
                updates = await self._gateway.get_updates(
                    offset=self._offset, poll_timeout=self._timeout
                )
                for update in sorted(updates, key=lambda value: value.update_id):
                    if self._stopping.is_set():
                        return
                    # The handler owns durable acceptance and advances offset only after it commits.
                    if self._offset is not None and update.update_id < self._offset:
                        continue
                    await self._handler(update)
                    self._offset = update.update_id + 1
                self.last_successful_poll = time.time()
                if self._heartbeat is not None:
                    await asyncio.to_thread(
                        _write_heartbeat,
                        self._heartbeat,
                        self.last_successful_poll,
                        self._workers_ready is not None and self._workers_ready(),
                    )
                delay = 1.0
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
