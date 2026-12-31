"""Readable activity stream, distinct from diagnostic JSON. All writes follow commits."""

from __future__ import annotations

import asyncio
import logging
import re
import sys
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from logging.handlers import QueueHandler, QueueListener, TimedRotatingFileHandler
from pathlib import Path
from queue import Queue
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.activity import Activity, links, operations, public_source
from mybots.jobs.models import Job

log = structlog.get_logger(__name__)
_stream = logging.getLogger("mybots.journal")
_stream.propagate = False
_stream.setLevel(logging.INFO)


@contextmanager
def journal(directory: Path | None, backups: int = 14) -> Generator[None]:
    """Daily UTC rotation, at most 'backups' archived files for each category."""
    outputs: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if directory:
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            for category in ("downloads", "commands", "errors"):
                handler = TimedRotatingFileHandler(
                    directory / f"{category}.log",
                    when="midnight",
                    utc=True,
                    backupCount=backups,
                    encoding="utf-8",
                )
                handler.addFilter(logging.Filter(f"mybots.journal.{category}"))
                outputs.append(handler)
        except OSError as exc:
            log.error("journal_file_unavailable", reason=type(exc).__name__)
    queue: Queue[logging.LogRecord] = Queue()
    sink = QueueHandler(queue)
    listener = QueueListener(queue, *outputs)
    listener.start()
    _stream.addHandler(sink)
    try:
        yield
    finally:
        _stream.removeHandler(sink)
        listener.stop()
        for output in outputs:
            output.close()


def write(event: Activity, category: str = "downloads") -> None:
    target = "errors" if event.error or event.result == "ошибка" else category
    _stream.getChild(target).info("[%s] %s", target, event.line())


def received(uid: int, username: str | None, command: str, urls: list[str]) -> None:
    verb = command if re.fullmatch(r"/[a-z][a-z0-9_]{0,31}", command) else ""
    if verb:
        write(Activity(datetime.now(UTC), uid, username, "Telegram", verb, "получено"), "commands")
    for url in urls:
        write(
            Activity(
                datetime.now(UTC),
                uid,
                username,
                "Telegram",
                verb or "ссылка",
                "получено",
                public_source(url),
            )
        )


async def record_job(sessions: async_sessionmaker[AsyncSession], job: Job) -> None:
    """Journal failure must never cause another send or change a job outcome."""
    try:
        async with asyncio.timeout(3), sessions() as db:
            events: list[Activity] = []
            if job.type == "delivery" and job.request_id:
                events = await links(db, None, 1000, delivery=UUID(str(job.payload["delivery_id"])))
            if not events:
                events = await operations(db, None, 1, job=job.id)
        for event in events:
            write(
                replace(event, at=datetime.now(UTC)),
                "commands" if event.action == "/song" and not event.files else "downloads",
            )
    except Exception as exc:
        log.warning("journal_event_unavailable", reason=type(exc).__name__)
