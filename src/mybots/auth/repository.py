"""AuthRepository Protocol defining persistence operations for WebApp sessions."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mybots.auth.models import WebAppSession


class AuthRepository(Protocol):
    """Persistence interface for auth.webapp_sessions."""

    async def create_session(
        self, session: AsyncSession, webapp_session: WebAppSession
    ) -> WebAppSession:
        """Persist a new WebApp session."""
        ...

    async def get_session_by_token_hash(
        self, session: AsyncSession, token_hash: str
    ) -> WebAppSession | None:
        """Look up session by its SHA-256 token hash."""
        ...

    async def get_session_by_init_data_hash(
        self, session: AsyncSession, init_data_hash: str
    ) -> WebAppSession | None:
        """Look up session by its initData SHA-256 hash (used for replay detection)."""
        ...

    async def touch_session(
        self, session: AsyncSession, session_id: UUID, last_seen_at: datetime
    ) -> bool:
        """Update last_seen_at timestamp for an active session."""
        ...

    async def revoke_session(
        self, session: AsyncSession, session_id: UUID, revoked_at: datetime
    ) -> bool:
        """Mark a single session as revoked."""
        ...

    async def revoke_all_user_sessions(
        self, session: AsyncSession, user_id: UUID, revoked_at: datetime
    ) -> int:
        """Revoke all active sessions for a user (e.g. on logout all / account blocked)."""
        ...
