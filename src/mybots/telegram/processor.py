"""Durable job that processes an already committed Telegram inbox row."""

from __future__ import annotations

from collections.abc import Mapping

from mybots.jobs.models import JobExecutionContext, JobResult
from mybots.telegram.router import TelegramUpdateRouter


class TelegramUpdateJobHandler:
    job_type = "telegram_update"

    def __init__(self, router: TelegramUpdateRouter) -> None:
        self.router = router

    async def execute(
        self, context: JobExecutionContext, payload: Mapping[str, object]
    ) -> JobResult:
        context.raise_if_cancelled()
        update_id = int(str(payload["update_id"]))
        await self.router.process_persisted(update_id)
        return JobResult(True, {"update_id": update_id})
