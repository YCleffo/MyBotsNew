"""RoleManagementService — authorized administrative role operations."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.access.models import AccessContext
from mybots.access.repository import PERM_ADMIN_ROLES_MANAGE, AccessRepository
from mybots.core.errors import AccessDeniedError

log = structlog.get_logger(__name__)


class RoleManagementService:
    """Administrative service for granting and revoking roles.

    Enforces that the caller has ``admin.roles.manage`` permission.
    """

    def __init__(self, repository: AccessRepository) -> None:
        self._repo = repository

    async def assign_role(
        self,
        session: AsyncSession,
        actor_context: AccessContext,
        target_user_id: UUID,
        role_code: str,
        expires_at: datetime | None = None,
    ) -> None:
        """Assign or re-grant a role to target_user_id on behalf of actor_context.

        Raises:
            AccessDeniedError: if actor lacks admin.roles.manage permission.
            UserNotFoundError: if target user does not exist.
            RoleNotFoundError: if role_code does not exist.
        """
        if not actor_context.has_permission(PERM_ADMIN_ROLES_MANAGE):
            log.warning(
                "unauthorized_role_management_attempt",
                actor_id=str(actor_context.user_id),
                target_user_id=str(target_user_id),
                role=role_code,
            )
            raise AccessDeniedError(PERM_ADMIN_ROLES_MANAGE)

        await self._repo.assign_role(
            session=session,
            user_id=target_user_id,
            role_code=role_code,
            granted_by_user_id=actor_context.user_id,
            expires_at=expires_at,
        )
        log.info(
            "admin_role_assigned",
            actor_id=str(actor_context.user_id),
            target_user_id=str(target_user_id),
            role=role_code,
            expires_at=expires_at.isoformat() if expires_at else None,
        )

    async def remove_role(
        self,
        session: AsyncSession,
        actor_context: AccessContext,
        target_user_id: UUID,
        role_code: str,
    ) -> None:
        """Remove a role from target_user_id on behalf of actor_context.

        Raises:
            AccessDeniedError: if actor lacks admin.roles.manage permission.
        """
        if not actor_context.has_permission(PERM_ADMIN_ROLES_MANAGE):
            raise AccessDeniedError(PERM_ADMIN_ROLES_MANAGE)

        await self._repo.remove_role(
            session=session,
            user_id=target_user_id,
            role_code=role_code,
        )
        log.info(
            "admin_role_removed",
            actor_id=str(actor_context.user_id),
            target_user_id=str(target_user_id),
            role=role_code,
        )
