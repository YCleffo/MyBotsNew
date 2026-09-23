"""Concrete access repository — RBAC persistence for core schema."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.access.models import AccessContext
from mybots.core.errors import RoleNotFoundError, UserNotFoundError
from mybots.db.models.core import (
    PermissionRow,
    RolePermissionRow,
    RoleRow,
    UserRoleRow,
    UserRow,
)


def _now() -> datetime:
    return datetime.now(tz=UTC)


class AccessRepositoryImpl:
    """Concrete implementation of the ``AccessRepository`` protocol."""

    async def get_access_context(
        self, session: AsyncSession, user_id: uuid.UUID
    ) -> AccessContext | None:
        """Return AccessContext for user_id, or None if user does not exist."""
        user_row = await session.get(UserRow, user_id)
        if user_row is None:
            return None

        now = _now()

        # Active roles: not expired
        role_stmt = (
            select(RoleRow.code)
            .join(UserRoleRow, UserRoleRow.role_id == RoleRow.id)
            .where(
                (UserRoleRow.user_id == user_id)
                & ((UserRoleRow.expires_at.is_(None)) | (UserRoleRow.expires_at > now))
            )
        )
        role_result = await session.execute(role_stmt)
        role_codes = frozenset(r for (r,) in role_result)

        # Active permissions inherited through active roles
        perm_stmt = (
            select(PermissionRow.code)
            .join(RolePermissionRow, RolePermissionRow.permission_id == PermissionRow.id)
            .join(UserRoleRow, UserRoleRow.role_id == RolePermissionRow.role_id)
            .where(
                (UserRoleRow.user_id == user_id)
                & ((UserRoleRow.expires_at.is_(None)) | (UserRoleRow.expires_at > now))
            )
        )
        perm_result = await session.execute(perm_stmt)
        perm_codes = frozenset(r for (r,) in perm_result)

        is_active = user_row.status == "active"
        return AccessContext(
            user_id=user_id,
            is_active=is_active,
            roles=role_codes,
            permissions=perm_codes,
        )

    async def assign_role(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        role_code: str,
        granted_by_user_id: uuid.UUID | None = None,
        expires_at: datetime | None = None,
    ) -> None:
        """Assign or re-grant a role to a user. Updates granted_at, granted_by, and expires_at on conflict."""
        role_result = await session.execute(select(RoleRow.id).where(RoleRow.code == role_code))
        role_id = role_result.scalar_one_or_none()
        if role_id is None:
            raise RoleNotFoundError(role_code)

        user_row = await session.get(UserRow, user_id)
        if user_row is None:
            raise UserNotFoundError(str(user_id))

        now = _now()
        stmt = (
            pg_insert(UserRoleRow)
            .values(
                user_id=user_id,
                role_id=role_id,
                granted_by_user_id=granted_by_user_id,
                granted_at=now,
                expires_at=expires_at,
            )
            .on_conflict_do_update(
                constraint="pk_core_user_roles",
                set_={
                    "granted_by_user_id": granted_by_user_id,
                    "granted_at": now,
                    "expires_at": expires_at,
                },
            )
        )
        await session.execute(stmt)

    async def remove_role(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        role_code: str,
    ) -> None:
        """Remove a role from a user.  Idempotent."""
        role_result = await session.execute(select(RoleRow.id).where(RoleRow.code == role_code))
        role_id = role_result.scalar_one_or_none()
        if role_id is None:
            return  # role doesn't exist → nothing to remove

        await session.execute(
            delete(UserRoleRow).where(
                (UserRoleRow.user_id == user_id) & (UserRoleRow.role_id == role_id)
            )
        )
