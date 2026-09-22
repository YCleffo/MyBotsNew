from __future__ import annotations

import asyncio
import signal
from dataclasses import dataclass

import structlog
from sqlalchemy.ext.asyncio import AsyncEngine

from mybots.config import AppSettings, load_settings
from mybots.db.engine import create_engine
from mybots.db.health import check_database, require_expected_schema
from mybots.logging import configure_logging

log = structlog.get_logger(__name__)


@dataclass(slots=True)
class Runtime:
    settings: AppSettings
    engine: AsyncEngine

    @classmethod
    async def create(cls) -> Runtime:
        settings = load_settings()
        configure_logging(settings.runtime.log_level)
        engine = create_engine(settings.postgres)
        await check_database(engine)
        await require_expected_schema(engine)
        log.info("runtime_ready", postgres="ready", schema="0001_greenfield")
        return cls(settings=settings, engine=engine)

    async def close(self) -> None:
        await self.engine.dispose()
        log.info("runtime_closed")


async def run() -> None:
    runtime = await Runtime.create()
    if not runtime.settings.runtime.run_forever:
        await runtime.close()
        return

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass

    try:
        await stop.wait()
    finally:
        await runtime.close()
