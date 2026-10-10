"""JobHandler protocol and handler registry."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from mybots.jobs.errors import DuplicateHandlerError, UnknownJobTypeError
from mybots.jobs.models import JobExecutionContext, JobResult


class JobHandler(Protocol):
    """Interface that every job handler must satisfy."""

    @property
    def job_type(self) -> str:
        """The canonical string identifying this job type (e.g. 'download')."""
        ...

    async def execute(
        self, context: JobExecutionContext, payload: Mapping[str, object]
    ) -> JobResult:
        """Execute the job with bounded context.

        Must raise ``CancelledJobError`` if cancellation is detected,
        ``RetryableJobError`` for temporary failures,
        or ``PermanentJobError`` for unrecoverable errors.
        Or return ``JobResult(success=True, ...)``.
        """
        ...


class JobHandlerRegistry:
    """Registry holding all known JobHandler implementations.

    Registration happens in Python code only.  Handlers are never dynamically
    imported from database-provided strings.
    """

    def __init__(self) -> None:
        self._handlers: dict[str, JobHandler] = {}
        self._frozen = False

    def register(self, handler: JobHandler) -> None:
        """Register a handler instance.  Fails if already registered or if frozen."""
        if self._frozen:
            raise RuntimeError("JobHandlerRegistry is frozen; cannot register new handlers.")
        key = handler.job_type
        if key in self._handlers:
            raise DuplicateHandlerError(key)
        self._handlers[key] = handler

    def freeze(self) -> None:
        """Lock registry against further registrations."""
        self._frozen = True

    def get(self, job_type: str) -> JobHandler | None:
        """Retrieve handler by job type or None."""
        return self._handlers.get(job_type)

    def require(self, job_type: str) -> JobHandler:
        """Retrieve handler by job type or raise UnknownJobTypeError."""
        handler = self._handlers.get(job_type)
        if handler is None:
            raise UnknownJobTypeError(job_type)
        return handler

    @property
    def registered_types(self) -> frozenset[str]:
        return frozenset(self._handlers)
