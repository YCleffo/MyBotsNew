"""AccessService — centralised permission/role enforcement.

Application handlers and services use this class for all access decisions.
No permission checks may be scattered through Telegram handlers.

Usage pattern::

    service = AccessService(repository=access_repo)

    async with session_scope(factory) as session:
        ctx = await service.get_access_context(session, user_id)
        service.require_permission(ctx, PERM_DOWNLOADS_CREATE)
"""

from __future__ import annotations

from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.access.models import AccessContext
from mybots.access.repository import (
    PERM_ADMIN_ACCESS,
    PERM_DOWNLOADS_CANCEL_OWN,
    PERM_DOWNLOADS_CREATE,
    PERM_SOURCES_USE,
    ROLE_ADMIN,
    ROLE_USER,
    AccessRepository,
)
from mybots.core.errors import AccessDeniedError, UserBlockedError, UserNotFoundError

__all__ = [
    "PERM_ADMIN_ACCESS",
    "PERM_DOWNLOADS_CANCEL_OWN",
    "PERM_DOWNLOADS_CREATE",
    "PERM_SOURCES_USE",
    "ROLE_ADMIN",
    "ROLE_USER",
    "AccessService",
]

log = structlog.get_logger(__name__)


class AccessService:
    """Provides access context retrieval and centralised permission enforcement.

    All dependencies are injected; no global state.
    """

    def __init__(self, repository: AccessRepository) -> None:
        self._repo = repository

    async def get_access_context(self, session: AsyncSession, user_id: UUID) -> AccessContext:
        """Load the current access context for a user.

        Raises:
            UserNotFoundError: if the user does not exist.
            UserBlockedError:  if the user is blocked/deleted.
        """
        ctx = await self._repo.get_access_context(session, user_id)
        if ctx is None:
            raise UserNotFoundError(str(user_id))
        if not ctx.is_active:
            log.warning("blocked_user_attempted_access", user_id=str(user_id))
            raise UserBlockedError()
        return ctx

    def has_permission(self, context: AccessContext, permission_code: str) -> bool:
        """Return True if the context includes the given permission."""
        return context.has_permission(permission_code)

    def require_permission(self, context: AccessContext, permission_code: str) -> None:
        """Raise ``AccessDeniedError`` if permission is absent."""
        if not context.has_permission(permission_code):
            log.warning(
                "permission_denied",
                user_id=str(context.user_id),
                permission=permission_code,
            )
            raise AccessDeniedError(permission_code)

    async def assign_role(
        self,
        session: AsyncSession,
        user_id: UUID,
        role_code: str,
        granted_by_user_id: UUID | None = None,
    ) -> None:
        """Assign a role to a user (idempotent)."""
        await self._repo.assign_role(session, user_id, role_code, granted_by_user_id)
        log.info(
            "role_assigned",
            user_id=str(user_id),
            role=role_code,
            granted_by=str(granted_by_user_id) if granted_by_user_id else None,
        )

    async def remove_role(
        self,
        session: AsyncSession,
        user_id: UUID,
        role_code: str,
    ) -> None:
        """Remove a role from a user (idempotent)."""
        await self._repo.remove_role(session, user_id, role_code)
        log.info("role_removed", user_id=str(user_id), role=role_code)
