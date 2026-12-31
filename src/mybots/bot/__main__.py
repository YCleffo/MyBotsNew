from __future__ import annotations

import asyncio
import signal
from contextlib import suppress
from hashlib import sha256

from sqlalchemy import text

from mybots.bootstrap import Runtime
from mybots.telegram.client import TelegramBotApiClient
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.ingress import TelegramIngress
from mybots.telegram.polling import POLL_HEARTBEAT, TelegramPollingService
from mybots.telegram.progress import TelegramProgress


async def run() -> None:
    runtime = await Runtime.create()
    token = runtime.settings.telegram.bot_token
    if token is None or not token.get_secret_value():
        await runtime.close()
        raise RuntimeError("TELEGRAM_BOT_TOKEN must be configured before polling can start")
    gateway = TelegramGateway(
        TelegramBotApiClient(
            base_url=runtime.settings.telegram.bot_api_base_url,
            token=token,
            timeout_seconds=runtime.settings.telegram.request_timeout_seconds,
        ),
        telegram_only=runtime.settings.runtime.telegram_only,
    )
    try:
        lock_key = int.from_bytes(
            sha256(token.get_secret_value().encode()).digest()[:8], "big", signed=True
        )
        async with runtime.engine.connect() as connection:
            try:
                claimed, backend_pid = (
                    await connection.execute(
                        text("SELECT pg_try_advisory_lock(:key), pg_backend_pid()"),
                        {"key": lock_key},
                    )
                ).one()
                await connection.commit()
                if not claimed:
                    raise RuntimeError("Another instance owns Telegram polling for this bot")
                POLL_HEARTBEAT.unlink(missing_ok=True)

                async def verify_owner() -> None:
                    pid = await connection.scalar(text("SELECT pg_backend_pid()"))
                    await connection.commit()
                    if pid != backend_pid:
                        raise RuntimeError("Telegram polling ownership connection changed")

                # Update sequences belong to one bot. Keep its checkpoint across
                # token rotations without inheriting a previous bot's offset.
                bot_id, separator, _ = token.get_secret_value().partition(":")
                if not separator or not bot_id.isascii() or not bot_id.isdecimal():
                    raise RuntimeError("Invalid Telegram bot ID")
                ingress = TelegramIngress(
                    runtime.session_factory, runtime.job_service, bot_key=f"bot:{bot_id}"
                )
                poller = TelegramPollingService(
                    gateway,
                    ingress.accept,
                    initial_offset=await ingress.initial_offset(),
                    timeout_seconds=runtime.settings.telegram.poll_timeout_seconds,
                    verify_owner=verify_owner,
                    heartbeat=POLL_HEARTBEAT,
                    workers_ready=lambda: all(worker.is_ready() for worker in runtime.job_workers),
                )
                stop = asyncio.Event()
                loop = asyncio.get_running_loop()
                for sig in (signal.SIGINT, signal.SIGTERM):
                    try:
                        loop.add_signal_handler(sig, stop.set)
                    except NotImplementedError:
                        pass
                task = asyncio.create_task(poller.run())
                progress = TelegramProgress(runtime.session_factory, gateway, runtime.job_service)
                notices = asyncio.create_task(progress.run(stop), name="telegram-progress")
                stop_task = asyncio.create_task(stop.wait())
                watched = {task, stop_task}
                web = None
                if runtime.workspace and runtime.settings.webapp.enabled:
                    from mybots.modules.api.server import serve

                    web = asyncio.create_task(serve(runtime.workspace), name="miniapp")
                    watched.add(web)
                try:
                    done, _pending = await asyncio.wait(
                        watched, return_when=asyncio.FIRST_COMPLETED
                    )
                    if web and web in done:
                        await web
                        raise RuntimeError("Mini App server stopped")
                    if task in done:
                        await task
                finally:
                    if web:
                        web.cancel()
                        await asyncio.gather(web, return_exceptions=True)
                    stop.set()
                    stop_task.cancel()
                    poller.stop()
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
                    await notices
                    POLL_HEARTBEAT.unlink(missing_ok=True)
            finally:
                # Advisory locks are session-scoped. Close the physical connection
                # rather than returning a locked connection to the engine pool.
                await connection.invalidate()
    finally:
        await gateway.close()
        await runtime.close()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
