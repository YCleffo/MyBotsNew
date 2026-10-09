from __future__ import annotations

import asyncio
import signal

from mybots.bootstrap import Runtime
from mybots.telegram.client import TelegramBotApiClient
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.polling import TelegramPollingService
from mybots.telegram.router import TelegramUpdateRouter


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
        )
    )
    router = TelegramUpdateRouter(
        session_factory=runtime.session_factory,
        gateway=gateway,
        download_service=runtime.download_service,
        delivery_service=runtime.delivery_service,
    )
    poller = TelegramPollingService(
        gateway,
        router.handle,
        initial_offset=await router.initial_offset(),
        timeout_seconds=runtime.settings.telegram.poll_timeout_seconds,
    )
    try:
        await poller.check_readiness()
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:
                pass
        task = asyncio.create_task(poller.run())
        stop_task = asyncio.create_task(stop.wait())
        try:
            done, _pending = await asyncio.wait(
                {task, stop_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if task in done:
                await task  # propagate a permanent polling error to the process supervisor
            else:
                poller.stop()
                await task
        finally:
            stop_task.cancel()
    finally:
        await gateway.close()
        await runtime.close()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
