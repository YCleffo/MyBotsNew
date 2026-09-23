"""Access repository protocol and stable permission/role constants.

The concrete implementation lives in ``mybots.db.repositories.access``.
This module defines only the interface and the canonical constant names.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mybots.access.models import AccessContext

# ─── Stable system permission codes ──────────────────────────────────────────
PERM_DOWNLOADS_CREATE = "downloads.create"
PERM_DOWNLOADS_CANCEL_OWN = "downloads.cancel_own"
PERM_SOURCES_USE = "sources.use"
PERM_ADMIN_ACCESS = "admin.access"
PERM_ADMIN_ROLES_MANAGE = "admin.roles.manage"

# ─── Stable system role codes ─────────────────────────────────────────────────
ROLE_USER = "user"
ROLE_ADMIN = "admin"


class AccessRepository(Protocol):
    """Persistence interface for RBAC operations."""

    async def get_access_context(
        self, session: AsyncSession, user_id: UUID
    ) -> AccessContext | None:
        """Return the access context for a user, or None if user not found."""
        ...

    async def assign_role(
        self,
        session: AsyncSession,
        user_id: UUID,
        role_code: str,
        granted_by_user_id: UUID | None = None,
        expires_at: datetime | None = None,
    ) -> None:
        """Assign or re-grant a role to a user. Updates granted_at, granted_by, and expires_at."""
        ...

    async def remove_role(
        self,
        session: AsyncSession,
        user_id: UUID,
        role_code: str,
    ) -> None:
        """Remove a role from a user.  Idempotent — silently succeeds if not assigned."""
        ...
