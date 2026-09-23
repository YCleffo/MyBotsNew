"""SQLAlchemy 2.x implementation of AuthRepository."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.auth.models import WebAppSession
from mybots.db.models.auth import WebAppSessionRow


def _session_from_row(row: WebAppSessionRow) -> WebAppSession:
    return WebAppSession(
        id=row.id,
        user_id=row.user_id,
        token_hash=row.token_hash,
        init_data_hash=row.init_data_hash,
        telegram_auth_date=row.telegram_auth_date,
        created_at=row.created_at,
        last_seen_at=row.last_seen_at,
        expires_at=row.expires_at,
        csrf_token_hash=row.csrf_token_hash,
        revoked_at=row.revoked_at,
    )


class AuthRepositoryImpl:
    """PostgreSQL implementation of ``AuthRepository``."""

    async def create_session(
        self, session: AsyncSession, webapp_session: WebAppSession
    ) -> WebAppSession:
        row = WebAppSessionRow(
            id=webapp_session.id,
            user_id=webapp_session.user_id,
            token_hash=webapp_session.token_hash,
            init_data_hash=webapp_session.init_data_hash,
            csrf_token_hash=webapp_session.csrf_token_hash,
            telegram_auth_date=webapp_session.telegram_auth_date,
            created_at=webapp_session.created_at,
            last_seen_at=webapp_session.last_seen_at,
            expires_at=webapp_session.expires_at,
            revoked_at=webapp_session.revoked_at,
        )
        session.add(row)
        await session.flush()
        return _session_from_row(row)

    async def get_session_by_token_hash(
        self, session: AsyncSession, token_hash: str
    ) -> WebAppSession | None:
        stmt = select(WebAppSessionRow).where(WebAppSessionRow.token_hash == token_hash)
        row = (await session.execute(stmt)).scalar_one_or_none()
        return _session_from_row(row) if row else None

    async def get_session_by_init_data_hash(
        self, session: AsyncSession, init_data_hash: str
    ) -> WebAppSession | None:
        stmt = select(WebAppSessionRow).where(WebAppSessionRow.init_data_hash == init_data_hash)
        row = (await session.execute(stmt)).scalar_one_or_none()
        return _session_from_row(row) if row else None

    async def touch_session(
        self, session: AsyncSession, session_id: UUID, last_seen_at: datetime
    ) -> bool:
        stmt = (
            update(WebAppSessionRow)
            .where(WebAppSessionRow.id == session_id)
            .where(WebAppSessionRow.revoked_at.is_(None))
            .values(last_seen_at=last_seen_at)
            .returning(WebAppSessionRow.id)
        )
        res = await session.execute(stmt)
        return res.scalar_one_or_none() is not None

    async def revoke_session(
        self, session: AsyncSession, session_id: UUID, revoked_at: datetime
    ) -> bool:
        stmt = (
            update(WebAppSessionRow)
            .where(WebAppSessionRow.id == session_id)
            .where(WebAppSessionRow.revoked_at.is_(None))
            .values(revoked_at=revoked_at)
            .returning(WebAppSessionRow.id)
        )
        res = await session.execute(stmt)
        return res.scalar_one_or_none() is not None

    async def revoke_all_user_sessions(
        self, session: AsyncSession, user_id: UUID, revoked_at: datetime
    ) -> int:
        stmt = (
            update(WebAppSessionRow)
            .where(WebAppSessionRow.user_id == user_id)
            .where(WebAppSessionRow.revoked_at.is_(None))
            .values(revoked_at=revoked_at)
            .returning(WebAppSessionRow.id)
        )
        res = await session.execute(stmt)
        return len(res.scalars().all())
