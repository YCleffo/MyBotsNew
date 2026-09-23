"""Domain models for RBAC: roles, permissions, access context."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Permission:
    id: UUID
    code: str
    description: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Role:
    id: UUID
    code: str
    title: str
    description: str | None
    is_system: bool
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AccessContext:
    """Immutable snapshot of a user's access state.

    Created fresh per request; never mutated.
    The ``is_active`` flag reflects user account status (not just roles).
    """

    user_id: UUID
    is_active: bool
    roles: frozenset[str]  # role codes
    permissions: frozenset[str]  # permission codes

    def has_permission(self, code: str) -> bool:
        return code in self.permissions

    def has_role(self, code: str) -> bool:
        return code in self.roles
